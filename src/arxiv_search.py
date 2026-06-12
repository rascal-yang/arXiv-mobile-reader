from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import arxiv
from rapidfuzz import fuzz

from .utils import UserFacingError, collapse_whitespace, is_arxiv_id, normalize_arxiv_id


TERM_EXPANSIONS = {
    "具身智能": [
        "embodied intelligence",
        "embodied AI",
        "embodied agents",
        "robot learning",
        "robotics",
        "robot manipulation",
        "robotic manipulation",
    ],
    "具身": ["embodied", "embodied AI", "embodied agents"],
    "机器人": ["robotics", "robot", "robot learning"],
    "机器人学习": ["robot learning", "robotics"],
    "人形机器人": ["humanoid robot", "humanoid robotics"],
    "世界模型": ["world model", "world models"],
    "多模态": ["multimodal", "multi-modal"],
    "视觉语言": ["vision language", "vision-language"],
    "强化学习": ["reinforcement learning"],
    "模仿学习": ["imitation learning"],
    "扩散策略": ["diffusion policy"],
    "vla": [
        "VLA",
        "vision-language-action",
        "vision language action",
        "robot",
        "robotics",
        "robot manipulation",
        "robotic manipulation",
    ],
    "vlm": ["VLM", "vision-language model", "vision language model"],
    "llm": ["LLM", "large language model"],
}


@dataclass
class PaperInfo:
    arxiv_id: str
    title: str
    authors: list[str]
    summary: str
    published: str
    pdf_url: str
    abs_url: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "arxiv_id": self.arxiv_id,
            "title": self.title,
            "authors": self.authors,
            "summary": self.summary,
            "published": self.published,
            "pdf_url": self.pdf_url,
            "abs_url": self.abs_url,
        }


@dataclass(frozen=True)
class QueryParts:
    text: str
    year: int | None = None


def _paper_from_result(result: arxiv.Result) -> PaperInfo:
    entry_id = result.entry_id or ""
    arxiv_id = normalize_arxiv_id(entry_id.rsplit("/", 1)[-1])
    return PaperInfo(
        arxiv_id=arxiv_id,
        title=collapse_whitespace(result.title),
        authors=[str(author) for author in result.authors],
        summary=collapse_whitespace(result.summary),
        published=result.published.date().isoformat() if result.published else "",
        pdf_url=result.pdf_url or f"https://arxiv.org/pdf/{arxiv_id}",
        abs_url=entry_id or f"https://arxiv.org/abs/{arxiv_id}",
    )


def get_paper_by_id(arxiv_id: str) -> PaperInfo:
    normalized = normalize_arxiv_id(arxiv_id)
    client = arxiv.Client()
    search = arxiv.Search(id_list=[normalized], max_results=1)
    try:
        results = list(client.results(search))
    except Exception as exc:
        raise UserFacingError(f"arXiv API 查询失败：{exc}") from exc
    if not results:
        raise UserFacingError(f"没找到 arXiv ID：{normalized}")
    return _paper_from_result(results[0])


def search_paper_by_title(title: str, max_results: int = 5) -> PaperInfo:
    scored = search_paper_candidates(title, max_results=max_results, sort_by_recent=False)
    best_score, best_result = scored[0]

    if best_score < 65:
        candidates = "\n".join(
            f"  {idx + 1}. [{score}] {collapse_whitespace(result.title)}"
            for idx, (score, result) in enumerate(scored)
        )
        print("标题匹配分数偏低，将默认使用最相关的第一项。候选结果：")
        print(candidates)

    return best_result


def search_paper_candidates(
    title: str,
    max_results: int = 5,
    *,
    sort_by_recent: bool = True,
) -> list[tuple[int, PaperInfo]]:
    query = collapse_whitespace(title)
    if not query:
        raise UserFacingError("请输入论文标题或使用 --id 指定 arXiv ID。")

    parts = _split_year_constraint(query)
    search_query = parts.text or query
    client = arxiv.Client()
    results: list[arxiv.Result] = []
    errors: list[str] = []
    sort_by = arxiv.SortCriterion.SubmittedDate if sort_by_recent else arxiv.SortCriterion.Relevance
    arxiv_limit = max(max_results * 4, 16 if parts.year else 10)
    for arxiv_query in _arxiv_queries_for_input(query):
        search = arxiv.Search(
            query=arxiv_query,
            max_results=arxiv_limit,
            sort_by=sort_by,
        )
        try:
            results = list(client.results(search))
        except Exception as exc:
            errors.append(str(exc))
            continue
        if results:
            break
    if not results and errors:
        raise UserFacingError(f"arXiv API 搜索失败：{errors[-1]}")
    if not results:
        raise UserFacingError(f"没有用标题搜到论文：{query}")

    papers: dict[str, PaperInfo] = {}
    for result in results:
        paper = _paper_from_result(result)
        if parts.year and not paper.published.startswith(str(parts.year)):
            continue
        papers.setdefault(paper.arxiv_id, paper)
    if not papers:
        raise UserFacingError(f"没有用标题搜到论文：{query}")

    scoring_query = _expanded_scoring_text(search_query)
    scored: list[tuple[int, PaperInfo]] = []
    for paper in papers.values():
        scored.append((_score_paper(search_query, scoring_query, parts.year, paper), paper))
    scored.sort(key=lambda item: (item[0], item[1].published), reverse=True)
    return scored[:max_results]


def _arxiv_queries_for_input(query: str) -> list[str]:
    parts = _split_year_constraint(query)
    search_query = parts.text or query
    expanded_groups = _expanded_term_groups(search_query)
    strong_title_queries = _strong_title_queries(search_query)
    queries = [*strong_title_queries, f'ti:"{search_query}" OR all:"{search_query}"']
    if expanded_groups:
        focused_query = _focused_keyword_domain_query(search_query)
        if focused_query:
            queries.append(focused_query)
        and_query = " AND ".join(_or_group(group) for group in expanded_groups)
        or_query = " OR ".join(_field_term(term) for group in expanded_groups for term in group)
        queries.extend([and_query, or_query])
    return list(dict.fromkeys(_with_year_filter(item, parts.year) for item in queries))


def _split_year_constraint(query: str) -> QueryParts:
    year: int | None = None

    def replace_year(match: re.Match[str]) -> str:
        nonlocal year
        value = int(match.group(1))
        if 1991 <= value <= 2099 and year is None:
            year = value
            return " "
        return match.group(0)

    text = re.sub(r"(?<!\d)((?:19|20)\d{2})(?!\d)", replace_year, query)
    return QueryParts(text=collapse_whitespace(text), year=year)


def _with_year_filter(query: str, year: int | None) -> str:
    if not year:
        return query
    return f"({query}) AND submittedDate:[{year}01010000 TO {year}12312359]"


def _strong_title_queries(query: str) -> list[str]:
    domain_terms = _domain_terms(query)
    queries: list[str] = []
    for token in _title_signal_tokens(query):
        title_query = f'ti:"{token}"'
        queries.append(title_query)
        if domain_terms:
            queries.append(f"{title_query} AND {_or_group(domain_terms)}")
    return queries[:4]


def _focused_keyword_domain_query(query: str) -> str:
    first_token, context_tokens = _first_token_and_context(query)
    if first_token and context_tokens:
        domain_terms = _domain_terms(" ".join(context_tokens))
        context_groups = _expanded_term_groups(" ".join(context_tokens))
        title_query = f'ti:"{first_token}"'
        if domain_terms:
            return f"{title_query} AND {_or_group(domain_terms)}"
        if context_groups:
            return f"{title_query} AND " + " AND ".join(_or_group(group) for group in context_groups)

    primary_groups: list[list[str]] = []
    domain_terms: list[str] = []
    for token in _query_tokens(query):
        key = token.lower()
        expansions = TERM_EXPANSIONS.get(key) or TERM_EXPANSIONS.get(token)
        if expansions:
            domain_terms.extend([token, *expansions])
        else:
            primary_groups.append([token])

    if not primary_groups or not domain_terms:
        return ""

    seen: set[str] = set()
    normalized_domain_terms: list[str] = []
    for term in domain_terms:
        cleaned = collapse_whitespace(term)
        lowered = cleaned.lower()
        if cleaned and lowered not in seen:
            normalized_domain_terms.append(cleaned)
            seen.add(lowered)

    primary_query = " AND ".join(_or_group(group) for group in primary_groups)
    domain_query = _or_group(normalized_domain_terms)
    return f"{primary_query} AND {domain_query}"


def _domain_terms(query: str) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    for token in _query_tokens(query):
        expansions = TERM_EXPANSIONS.get(token.lower()) or TERM_EXPANSIONS.get(token)
        if not expansions:
            continue
        for term in [token, *expansions]:
            cleaned = collapse_whitespace(term)
            lowered = cleaned.lower()
            if cleaned and lowered not in seen:
                terms.append(cleaned)
                seen.add(lowered)
    return terms


def _first_token_and_context(query: str) -> tuple[str, list[str]]:
    tokens = _query_tokens(query)
    if not tokens:
        return "", []
    return tokens[0], tokens[1:]


def _title_signal_tokens(query: str) -> list[str]:
    tokens = _query_tokens(query)
    has_domain = bool(_domain_terms(query))
    signals: list[str] = []
    for index, token in enumerate(tokens):
        if TERM_EXPANSIONS.get(token.lower()) or TERM_EXPANSIONS.get(token):
            continue
        if index == 0 and re.search(r"[A-Za-z]", token) and len(token) >= 3:
            signals.append(token)
        elif token.isupper() and len(token) >= 4:
            signals.append(token)
        elif any(char.isdigit() for char in token) and len(token) >= 3:
            signals.append(token)
        elif has_domain and index == 0 and re.search(r"[A-Za-z]", token) and len(token) >= 4:
            signals.append(token)
    return list(dict.fromkeys(signals))


def _expanded_term_groups(query: str) -> list[list[str]]:
    tokens = _query_tokens(query)
    groups: list[list[str]] = []
    for token in tokens:
        key = token.lower()
        expansions = TERM_EXPANSIONS.get(key) or TERM_EXPANSIONS.get(token)
        terms = [token]
        if expansions:
            terms.extend(expansions)
        normalized = []
        for term in terms:
            term = collapse_whitespace(term)
            if term and term.lower() not in {item.lower() for item in normalized}:
                normalized.append(term)
        if normalized:
            groups.append(normalized)
    return groups


def _query_tokens(query: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9][A-Za-z0-9_-]*|[\u4e00-\u9fff]+", query)


def _field_term(term: str) -> str:
    escaped = term.replace('"', '\\"')
    return f'all:"{escaped}"'


def _or_group(terms: list[str]) -> str:
    if len(terms) == 1:
        return _field_term(terms[0])
    return "(" + " OR ".join(_field_term(term) for term in terms) + ")"


def _expanded_scoring_text(query: str) -> str:
    terms: list[str] = []
    for group in _expanded_term_groups(query):
        terms.extend(group[:3])
    return " ".join(terms) or query


def _score_paper(query: str, scoring_query: str, year: int | None, paper: PaperInfo) -> int:
    title_score = float(fuzz.token_set_ratio(scoring_query.lower(), paper.title.lower()))
    summary_score = float(fuzz.token_set_ratio(scoring_query.lower(), paper.summary.lower())) * 0.35
    score = max(title_score, summary_score)
    title_upper = paper.title.upper()
    for token in _title_signal_tokens(query):
        token_upper = token.upper()
        if re.match(rf"^{re.escape(token_upper)}\s*[:\-]", title_upper):
            score += 150
        elif re.search(rf"(^|[^A-Z0-9]){re.escape(token_upper)}([^A-Z0-9]|$)", title_upper):
            score += 20
    if year and paper.published.startswith(str(year)):
        score += 5
    return int(round(score))


def resolve_paper(query: str | None = None, arxiv_id: str | None = None) -> PaperInfo:
    if arxiv_id:
        return get_paper_by_id(arxiv_id)
    if query and is_arxiv_id(query):
        return get_paper_by_id(query)
    if query:
        return search_paper_by_title(query)
    raise UserFacingError("请输入论文标题，或使用 --id 指定 arXiv ID。")
