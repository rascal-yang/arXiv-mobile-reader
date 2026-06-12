from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

import arxiv
import requests
from openai import OpenAI

from .arxiv_search import (
    PaperInfo,
    TERM_EXPANSIONS,
    _paper_from_result,
    _query_tokens,
    _split_year_constraint,
    _title_signal_tokens,
    _with_year_filter,
    search_paper_candidates,
)
from .utils import UserFacingError, collapse_whitespace


QUERY_SYSTEM_PROMPT = """你是 arXiv 检索 query 生成器。

任务：
根据用户线索，生成适合 arXiv API 搜索的英文关键词组合。

要求：
1. 不要返回论文结论，不要编造论文。
2. 只输出 JSON。
3. 扩展缩写、公司名、模型名、中文研究领域词。
4. 给出 3 到 6 组检索 query，按优先级排序。
5. query 应该适合 arXiv 的 all/title 检索。
6. 对中文词要翻译成英文研究术语。
7. 对容易混淆的词给出变体，例如 GROOT -> GR00T, Groot, NVIDIA GR00T。
8. 如果线索中有可能是论文名、模型名、系统名或缩写的词，例如 IMPACT、GR00T、RT-2、RDT，要把它当作强线索，优先生成包含该词的 query。
9. 研究方向词例如 VLA、embodied AI、robot learning 可能只是弱线索，不应覆盖疑似论文名/模型名。
10. 用户输入通常采用“第一个词是论文名/系统名线索，后面的词是研究领域或上下文”的格式，例如 "IMPACT 2026"、"impact vla"、"GROOT nvidia vla"。第一个词要优先进入 title query，后续词用于限定领域、机构或摘要上下文。

输出 JSON：
{
  "normalized_clues": ["..."],
  "expanded_keywords": ["..."],
    "queries": [
    {
      "priority": 1,
      "query": "GR00T NVIDIA robot foundation model",
      "reason": "..."
    }
  ]
}"""


RANK_SYSTEM_PROMPT = """你是 arXiv 论文候选排序助手。

任务：
根据用户线索，从提供的 arXiv 候选中选出最可能的 5 篇，并按 arXiv 日期从新到旧排序。

重要规则：
1. 只能使用我提供的候选列表，不允许编造新论文。
2. 明显无关的候选应剔除。
3. 优先考虑标题、摘要、作者/机构和用户线索的强匹配。
4. 排序第一原则是日期从新到旧；但明显无关的候选不要进入 selected。
5. 疑似论文名、模型名、系统名或缩写的强线索优先级高于宽泛研究方向词。比如线索包含 IMPACT 时，标题含 IMPACT 的候选通常应优先于只讨论 impact/effect 的候选。
6. 用户输入的第一个词通常是标题/系统名强线索，后面的词通常是研究领域、机构或上下文。排序时应优先标题匹配第一个词，再用后续词判断领域相关性。
7. 输出严格 JSON，不要输出 Markdown。

输出 JSON：
{
  "selected": [
    {
      "rank": 1,
      "arxiv_id": "",
      "title": "",
      "date": "",
      "match_reason": "",
      "confidence": "high | medium | low"
    }
  ],
  "rejected": [
    {
      "arxiv_id": "",
      "title": "",
      "reason": ""
    }
  ]
}"""


WEB_DISCOVERY_PROMPT = """你是论文检索助手。请使用联网搜索帮助找到真实 arXiv 论文。

任务：
根据用户线索，找出最可能对应的 arXiv 论文标题候选，最多 5 个，按 arXiv 日期从新到旧排序。

重要规则：
1. 必须优先搜索 arXiv 页面、论文标题、摘要页或可信论文索引。
2. 用户输入通常是“第一个词是标题/系统名线索，后面的词是研究领域、机构或关键词”。第一个词必须作为最强标题线索。
3. 不要编造 arXiv ID；不确定时 arxiv_id 可以为空，但 title 必须来自搜索结果。
4. 只输出 JSON，不要 Markdown，不要解释。

输出 JSON：
{
  "candidates": [
    {
      "title": "",
      "arxiv_id": "",
      "date": "",
      "reason": "",
      "confidence": "high | medium | low"
    }
  ]
}"""


@dataclass
class DiscoveryCandidate:
    score: float
    paper: PaperInfo
    reason: str = ""
    confidence: str = ""


@dataclass
class DiscoveryResult:
    candidates: list[DiscoveryCandidate]
    used_llm: bool
    queries: list[str]


@dataclass
class DiscoveryLLMConfig:
    api_key: str
    model: str
    base_url: str
    reasoning_effort: str | None = None
    thinking_enabled: bool = False
    timeout: float = 25.0


def discover_papers(
    clues: str,
    max_results: int = 5,
    *,
    context: str | None = None,
    excluded_ids: list[str] | None = None,
) -> DiscoveryResult:
    clues = collapse_whitespace(clues)
    if not clues:
        raise UserFacingError("请输入论文标题、arXiv ID、研究领域或关键词。")

    excluded = {item.strip().lower() for item in excluded_ids or [] if item.strip()}
    search_limit = max_results + len(excluded)

    fast = _fast_local_discovery(clues, max_results=search_limit)
    if fast is not None:
        filtered_fast = _without_excluded(fast, excluded, max_results)
        if filtered_fast.candidates or not excluded:
            return filtered_fast

    parts = _split_year_constraint(clues)
    llm_clues = parts.text or clues
    llm_input = llm_clues
    if context:
        llm_input = (
            f"{llm_clues}\n\n"
            "对话上下文，仅用于理解用户补充、限定或排除条件：\n"
            f"{context}"
        )

    try:
        config = _llm_config_from_env()
    except UserFacingError:
        fallback = search_paper_candidates(clues, max_results=search_limit)
        return DiscoveryResult(
            candidates=[
                DiscoveryCandidate(float(score), paper)
                for score, paper in fallback
                if paper.arxiv_id.lower() not in excluded
            ][:max_results],
            used_llm=False,
            queries=[clues],
        )

    if _env_bool("DISCOVERY_WEB_SEARCH_ENABLED", default=False):
        try:
            web_result = _discover_with_web_search(config, llm_input, max_results=search_limit)
            if web_result.candidates:
                filtered_web = _without_excluded(web_result, excluded, max_results)
                if filtered_web.candidates or not excluded:
                    return filtered_web
        except Exception as exc:
            print(f"[paper-discovery] web search discovery failed: {type(exc).__name__}: {exc}", flush=True)
            if _env_bool("DISCOVERY_WEB_SEARCH_ONLY", default=True):
                fallback = search_paper_candidates(clues, max_results=search_limit)
                return DiscoveryResult(
                    candidates=[
                        DiscoveryCandidate(float(score), paper)
                        for score, paper in fallback
                        if paper.arxiv_id.lower() not in excluded
                    ][:max_results],
                    used_llm=False,
                    queries=[clues],
                )

    try:
        queries = _generate_queries(config, llm_input)
        papers = _collect_arxiv_candidates(
            queries,
            per_query_limit=int(os.getenv("DISCOVERY_ARXIV_PER_QUERY_LIMIT", "8")),
            year=parts.year,
        )
        for _, paper in search_paper_candidates(clues, max_results=10):
            papers.setdefault(paper.arxiv_id, paper)
        if not papers:
            raise UserFacingError("没有找到 arXiv 候选。")
        ranked = _rank_candidates(config, llm_input, list(papers.values()), max_results=search_limit)
        ranked = _merge_strong_title_matches(clues, list(papers.values()), ranked, search_limit)
        ranked = [candidate for candidate in ranked if candidate.paper.arxiv_id.lower() not in excluded]
        if ranked:
            return DiscoveryResult(candidates=ranked[:max_results], used_llm=True, queries=queries)
    except Exception as exc:
        print(f"[paper-discovery] LLM discovery failed, fallback to arXiv search: {type(exc).__name__}: {exc}", flush=True)

    fallback = search_paper_candidates(clues, max_results=search_limit)
    return DiscoveryResult(
        candidates=[
            DiscoveryCandidate(float(score), paper)
            for score, paper in fallback
            if paper.arxiv_id.lower() not in excluded
        ][:max_results],
        used_llm=False,
        queries=[clues],
    )


def _without_excluded(result: DiscoveryResult, excluded: set[str], max_results: int) -> DiscoveryResult:
    if not excluded:
        return DiscoveryResult(
            candidates=result.candidates[:max_results],
            used_llm=result.used_llm,
            queries=result.queries,
        )
    return DiscoveryResult(
        candidates=[
            candidate
            for candidate in result.candidates
            if candidate.paper.arxiv_id.lower() not in excluded
        ][:max_results],
        used_llm=result.used_llm,
        queries=result.queries,
    )


def _llm_config_from_env() -> DiscoveryLLMConfig:
    api_key = (
        os.getenv("DISCOVERY_LLM_API_KEY")
        or os.getenv("BACKUP_LLM_API_KEY")
        or os.getenv("DEEPSEEK_API_KEY")
        or os.getenv("LLM_API_KEY")
    )
    model = os.getenv("DISCOVERY_LLM_MODEL") or os.getenv("BACKUP_LLM_MODEL") or os.getenv("LLM_MODEL")
    base_url = (
        os.getenv("DISCOVERY_LLM_BASE_URL")
        or os.getenv("BACKUP_LLM_BASE_URL")
        or os.getenv("LLM_BASE_URL")
        or "https://api.deepseek.com"
    )
    if not api_key or not model:
        raise UserFacingError("缺少 DISCOVERY_LLM_API_KEY/DISCOVERY_LLM_MODEL，且没有可复用的 LLM 配置。")
    return DiscoveryLLMConfig(
        api_key=api_key,
        model=model,
        base_url=base_url,
        reasoning_effort=os.getenv("DISCOVERY_LLM_REASONING_EFFORT") or "low",
        thinking_enabled=_env_bool("DISCOVERY_LLM_ENABLE_THINKING", default=False),
        timeout=float(os.getenv("DISCOVERY_LLM_TIMEOUT", "25")),
    )


def _fast_local_discovery(clues: str, max_results: int) -> DiscoveryResult | None:
    parts = _split_year_constraint(clues)
    try:
        local = search_paper_candidates(clues, max_results=max(max_results, 5))
    except UserFacingError:
        return None

    if not local:
        return None

    should_use_fast = parts.year is not None or (
        local[0][0] >= int(os.getenv("DISCOVERY_FAST_SCORE", "120"))
        and _paper_matches_context(parts.text or clues, local[0][1])
    )
    if not should_use_fast:
        return None

    candidates = [
        DiscoveryCandidate(float(score), paper, reason=_fast_reason(parts.year, score), confidence="high")
        for score, paper in local[:max_results]
    ]
    return DiscoveryResult(candidates=candidates, used_llm=False, queries=[clues])


def _discover_with_web_search(config: DiscoveryLLMConfig, clues: str, max_results: int) -> DiscoveryResult:
    parsed = _anthropic_web_search_json(
        config,
        WEB_DISCOVERY_PROMPT,
        f"用户线索：{clues}",
    )
    candidates: list[DiscoveryCandidate] = []
    seen: set[str] = set()
    for item in parsed.get("candidates") or []:
        if not isinstance(item, dict):
            continue
        arxiv_id = collapse_whitespace(str(item.get("arxiv_id") or ""))
        title = collapse_whitespace(str(item.get("title") or ""))
        if not arxiv_id and not title:
            continue
        try:
            if arxiv_id:
                paper = _paper_by_id(arxiv_id)
            else:
                paper = search_paper_candidates(title, max_results=1, sort_by_recent=False)[0][1]
        except Exception:
            continue
        if paper.arxiv_id in seen:
            continue
        seen.add(paper.arxiv_id)
        candidates.append(
            DiscoveryCandidate(
                score=_confidence_score(str(item.get("confidence") or "")),
                paper=paper,
                reason=collapse_whitespace(str(item.get("reason") or "DeepSeek 联网搜索候选。")),
                confidence=collapse_whitespace(str(item.get("confidence") or "")),
            )
        )
        if len(candidates) >= max_results:
            break

    candidates.sort(key=lambda item: (_web_relevance_score(clues, item.paper), item.paper.published), reverse=True)
    return DiscoveryResult(candidates=candidates, used_llm=True, queries=[f"web:{clues}"])


def _paper_by_id(arxiv_id: str) -> PaperInfo:
    client = arxiv.Client()
    results = list(client.results(arxiv.Search(id_list=[arxiv_id], max_results=1)))
    if not results:
        raise UserFacingError(f"没找到 arXiv ID：{arxiv_id}")
    return _paper_from_result(results[0])


def _web_relevance_score(clues: str, paper: PaperInfo) -> int:
    tokens = _query_tokens(_split_year_constraint(clues).text or clues)
    if not tokens:
        return 0
    first = tokens[0]
    score = 0
    title = paper.title.lower()
    loose_title = title.replace("0", "o")
    loose_first = first.lower().replace("0", "o")
    if re.match(rf"^{re.escape(loose_first)}\s*[:\-]", loose_title):
        score += 120
    elif re.search(rf"(^|[^a-z0-9]){re.escape(loose_first)}([^a-z0-9]|$)", loose_title):
        score += 70
    if _paper_matches_context(clues, paper):
        score += 50
    return score


def _fast_reason(year: int | None, score: int) -> str:
    if year:
        return f"匹配年份 {year}，并按标题/摘要相关性排序。"
    return f"标题强匹配，快速检索分 {score}。"


def _paper_matches_context(clues: str, paper: PaperInfo) -> bool:
    title_signals = {token.lower() for token in _title_signal_tokens(clues)}
    context_groups: list[list[str]] = []
    for token in _query_tokens(clues)[1:]:
        if token.lower() in title_signals:
            continue
        expansions = TERM_EXPANSIONS.get(token.lower()) or TERM_EXPANSIONS.get(token)
        context_groups.append(expansions or [token])

    if not context_groups:
        return True

    searchable = f"{paper.title} {paper.summary}".lower()
    return all(any(_term_matches_text(term, searchable) for term in group) for group in context_groups)


def _term_matches_text(term: str, text: str) -> bool:
    normalized = collapse_whitespace(term).lower()
    if not normalized:
        return False
    if re.fullmatch(r"[a-z0-9_-]+", normalized):
        return re.search(rf"(^|[^a-z0-9]){re.escape(normalized)}([^a-z0-9]|$)", text) is not None
    return normalized in text


def _generate_queries(config: DiscoveryLLMConfig, clues: str) -> list[str]:
    parsed = _chat_json(
        config,
        QUERY_SYSTEM_PROMPT,
        f"用户线索：\n{clues}",
    )
    queries: list[str] = []
    for item in parsed.get("queries") or []:
        if isinstance(item, dict):
            query = collapse_whitespace(str(item.get("query") or ""))
        else:
            query = collapse_whitespace(str(item))
        if query and query.lower() not in {existing.lower() for existing in queries}:
            queries.append(query)
    if clues.lower() not in {query.lower() for query in queries}:
        queries.append(clues)
    return queries[: int(os.getenv("DISCOVERY_MAX_LLM_QUERIES", "4"))]


def _collect_arxiv_candidates(
    queries: list[str],
    per_query_limit: int = 8,
    year: int | None = None,
) -> dict[str, PaperInfo]:
    client = arxiv.Client()
    papers: dict[str, PaperInfo] = {}
    for query in queries:
        for arxiv_query in _arxiv_query_variants(query, year):
            search = arxiv.Search(
                query=arxiv_query,
                max_results=per_query_limit,
                sort_by=arxiv.SortCriterion.SubmittedDate,
            )
            try:
                results = list(client.results(search))
            except Exception as exc:
                print(f"[paper-discovery] arXiv query failed: {arxiv_query}: {exc}", flush=True)
                continue
            for result in results:
                paper = _paper_from_result(result)
                if year and not paper.published.startswith(str(year)):
                    continue
                papers.setdefault(paper.arxiv_id, paper)
            if results:
                break
    return papers


def _rank_candidates(
    config: DiscoveryLLMConfig,
    clues: str,
    papers: list[PaperInfo],
    max_results: int,
) -> list[DiscoveryCandidate]:
    paper_by_id = {paper.arxiv_id: paper for paper in papers}
    payload = {
        "user_clues": clues,
        "candidates": [
            {
                "arxiv_id": paper.arxiv_id,
                "title": paper.title,
                "authors": paper.authors[:6],
                "date": paper.published,
                "summary": paper.summary[:1200],
            }
            for paper in papers[:40]
        ],
    }
    parsed = _chat_json(
        config,
        RANK_SYSTEM_PROMPT,
        json.dumps(payload, ensure_ascii=False),
    )
    selected: list[DiscoveryCandidate] = []
    for item in parsed.get("selected") or []:
        if not isinstance(item, dict):
            continue
        arxiv_id = collapse_whitespace(str(item.get("arxiv_id") or ""))
        paper = paper_by_id.get(arxiv_id)
        if not paper:
            continue
        selected.append(
            DiscoveryCandidate(
                score=_confidence_score(str(item.get("confidence") or "")),
                paper=paper,
                reason=collapse_whitespace(str(item.get("match_reason") or "")),
                confidence=collapse_whitespace(str(item.get("confidence") or "")),
            )
        )
    selected.sort(key=lambda item: item.paper.published, reverse=True)
    return selected[:max_results]


def _chat_json(config: DiscoveryLLMConfig, system_prompt: str, user_content: str) -> dict[str, Any]:
    client = OpenAI(api_key=config.api_key, base_url=config.base_url, timeout=config.timeout)
    request_kwargs: dict[str, Any] = {
        "model": config.model,
        "temperature": 0.0,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
    }
    if config.reasoning_effort:
        request_kwargs["reasoning_effort"] = config.reasoning_effort
    if config.thinking_enabled:
        request_kwargs["extra_body"] = {"thinking": {"type": "enabled"}}
    response = client.chat.completions.create(**request_kwargs)
    content = response.choices[0].message.content or ""
    return _parse_json_object(content)


def _anthropic_web_search_json(config: DiscoveryLLMConfig, system_prompt: str, user_content: str) -> dict[str, Any]:
    base_url = (os.getenv("DISCOVERY_WEB_SEARCH_BASE_URL") or "https://api.deepseek.com/anthropic").rstrip("/")
    model = os.getenv("DISCOVERY_WEB_SEARCH_MODEL") or "claude-opus-4-20250514"
    payload = {
        "model": model,
        "max_tokens": int(os.getenv("DISCOVERY_WEB_SEARCH_MAX_TOKENS", "1200")),
        "temperature": 0,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_content}],
        "tools": [
            {
                "type": "web_search_20250305",
                "name": "web_search",
                "max_uses": int(os.getenv("DISCOVERY_WEB_SEARCH_MAX_USES", "3")),
            }
        ],
        "tool_choice": {"type": "auto"},
    }
    response = requests.post(
        f"{base_url}/v1/messages",
        headers={
            "x-api-key": config.api_key,
            "anthropic-version": os.getenv("DISCOVERY_WEB_SEARCH_ANTHROPIC_VERSION", "2023-06-01"),
            "content-type": "application/json",
        },
        json=payload,
        timeout=float(os.getenv("DISCOVERY_WEB_SEARCH_TIMEOUT", str(config.timeout))),
    )
    response.raise_for_status()
    result = response.json()
    content_parts: list[str] = []
    for block in result.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            content_parts.append(str(block.get("text") or ""))
    if not content_parts:
        raise ValueError(f"DeepSeek web search response has no text content: {result}")
    for content in reversed(content_parts):
        try:
            return _parse_json_object(content)
        except json.JSONDecodeError:
            continue
    try:
        return _parse_json_object("\n".join(content_parts))
    except json.JSONDecodeError:
        arxiv_ids = _arxiv_ids_from_web_response(result)
        if arxiv_ids:
            return {"candidates": [{"arxiv_id": arxiv_id, "title": "", "confidence": "medium"} for arxiv_id in arxiv_ids]}
        raise


def _arxiv_ids_from_web_response(result: dict[str, Any]) -> list[str]:
    raw = json.dumps(result, ensure_ascii=False)
    ids: list[str] = []
    for match in re.finditer(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})(?:v\d+)?", raw, flags=re.IGNORECASE):
        arxiv_id = match.group(1)
        if arxiv_id not in ids:
            ids.append(arxiv_id)
    return ids


def _parse_json_object(content: str) -> dict[str, Any]:
    content = content.strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", content)
        if not match:
            raise
        parsed = json.loads(match.group(0))
    if not isinstance(parsed, dict):
        raise ValueError("LLM output is not a JSON object")
    return parsed


def _arxiv_query_variants(query: str, year: int | None = None) -> list[str]:
    tokens = _query_tokens(query)
    variants = [f'ti:"{query}" OR all:"{query}"']
    if tokens:
        variants.append(" AND ".join(_field_term(token) for token in tokens))
        variants.append(" OR ".join(_field_term(token) for token in tokens))
    return list(dict.fromkeys(_with_year_filter(item, year) for item in variants))


def _query_tokens(query: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9][A-Za-z0-9_-]*|[\u4e00-\u9fff]+", query)


def _field_term(term: str) -> str:
    escaped = term.replace('"', '\\"')
    return f'all:"{escaped}"'


def _confidence_score(confidence: str) -> float:
    lowered = confidence.strip().lower()
    if lowered == "high":
        return 100.0
    if lowered == "medium":
        return 70.0
    if lowered == "low":
        return 40.0
    return 50.0


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "enabled"}


def _merge_strong_title_matches(
    clues: str,
    papers: list[PaperInfo],
    ranked: list[DiscoveryCandidate],
    max_results: int,
) -> list[DiscoveryCandidate]:
    strong_tokens = [
        token.upper()
        for token in _query_tokens(clues)
        if re.search(r"[A-Za-z]", token) and len(token) >= 4
    ]
    if not strong_tokens:
        return ranked[:max_results]

    existing = {candidate.paper.arxiv_id for candidate in ranked}
    strong_matches: list[DiscoveryCandidate] = []
    for paper in papers:
        title_upper = paper.title.upper()
        for token in strong_tokens:
            if re.search(rf"(^|[^A-Z0-9]){re.escape(token)}([^A-Z0-9]|$)", title_upper):
                if paper.arxiv_id not in existing:
                    strong_matches.append(
                        DiscoveryCandidate(
                            score=95.0,
                            paper=paper,
                            reason=f"标题包含强线索 {token}。",
                            confidence="high",
                        )
                    )
                    existing.add(paper.arxiv_id)
                break

    combined = strong_matches + ranked
    combined.sort(key=lambda item: item.paper.published, reverse=True)
    return combined[:max_results]
