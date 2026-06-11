from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import arxiv
from rapidfuzz import fuzz

from .utils import UserFacingError, collapse_whitespace, is_arxiv_id, normalize_arxiv_id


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
    query = collapse_whitespace(title)
    if not query:
        raise UserFacingError("请输入论文标题或使用 --id 指定 arXiv ID。")

    client = arxiv.Client()
    search = arxiv.Search(
        query=f'ti:"{query}" OR all:"{query}"',
        max_results=max_results,
        sort_by=arxiv.SortCriterion.Relevance,
    )
    try:
        results = list(client.results(search))
    except Exception as exc:
        raise UserFacingError(f"arXiv API 搜索失败：{exc}") from exc
    if not results:
        raise UserFacingError(f"没有用标题搜到论文：{query}")

    scored: list[tuple[int, arxiv.Result]] = [
        (fuzz.token_set_ratio(query.lower(), collapse_whitespace(r.title).lower()), r)
        for r in results
    ]
    scored.sort(key=lambda item: item[0], reverse=True)
    best_score, best_result = scored[0]

    if best_score < 65:
        candidates = "\n".join(
            f"  {idx + 1}. [{score}] {collapse_whitespace(result.title)}"
            for idx, (score, result) in enumerate(scored)
        )
        print("标题匹配分数偏低，将默认使用最相关的第一项。候选结果：")
        print(candidates)

    return _paper_from_result(best_result)


def resolve_paper(query: str | None = None, arxiv_id: str | None = None) -> PaperInfo:
    if arxiv_id:
        return get_paper_by_id(arxiv_id)
    if query and is_arxiv_id(query):
        return get_paper_by_id(query)
    if query:
        return search_paper_by_title(query)
    raise UserFacingError("请输入论文标题，或使用 --id 指定 arXiv ID。")
