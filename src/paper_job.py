from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .arxiv_search import resolve_paper
from .deploy import deploy_output, public_url_for
from .html_cleaner import CleanedPaper, clean_html
from .html_fetcher import fetch_html
from .page_builder import build_page
from .translator import (
    TranslationPair,
    build_fallback_pairs,
    summarize_pairs,
    translate_chunks,
    translate_chunks_progressively,
)
from .utils import UserFacingError, ensure_dirs


ProgressCallback = Callable[[str], None]


@dataclass
class PaperJobResult:
    paper: dict[str, Any]
    read_url: str
    output_path: Path
    brief_summary: str


TranslationUpdateCallback = Callable[[PaperJobResult, int, int], None]


@dataclass
class InitialPaperJobResult(PaperJobResult):
    cleaned: CleanedPaper
    source_url: str


def generate_paper_reader(
    query: str | None = None,
    arxiv_id: str | None = None,
    *,
    mode: str = "full",
    translate: bool = True,
    deploy: bool = True,
    progress: ProgressCallback | None = None,
) -> PaperJobResult:
    ensure_dirs()

    def report(message: str) -> None:
        if progress:
            progress(message)

    paper_info = resolve_paper(query, arxiv_id)
    paper = paper_info.as_dict()
    report(f"已找到论文：{paper['title']} ({paper['arxiv_id']})")

    fetched = fetch_html(paper["arxiv_id"])
    report(f"已获取 HTML：{fetched.source_name}")

    cleaned = clean_html(fetched.html, fetched.source_url, mode=mode)
    if translate:
        report("正在翻译正文")
        pairs = translate_chunks(cleaned.chunks)
    else:
        pairs = build_fallback_pairs(cleaned.chunks)

    brief_summary = summarize_pairs(pairs, paper["title"], paper["summary"])
    translation_status = "completed" if translate else "disabled"
    output_path = build_page(paper, cleaned, pairs, brief_summary, fetched.source_url, translation_status)
    report("已生成本地阅读页")

    if deploy:
        report("正在部署到 Cloudflare Pages")
        deploy_output()

    read_url = public_url_for(paper["arxiv_id"], output_path)
    return PaperJobResult(
        paper=paper,
        read_url=read_url,
        output_path=output_path,
        brief_summary=brief_summary,
    )


def generate_initial_reader(
    query: str | None = None,
    arxiv_id: str | None = None,
    *,
    mode: str = "full",
    deploy: bool = True,
    progress: ProgressCallback | None = None,
) -> InitialPaperJobResult:
    ensure_dirs()

    def report(message: str) -> None:
        if progress:
            progress(message)

    paper_info = resolve_paper(query, arxiv_id)
    paper = paper_info.as_dict()
    report(f"已找到论文：{paper['title']} ({paper['arxiv_id']})")

    fetched = fetch_html(paper["arxiv_id"])
    report(f"已获取 HTML：{fetched.source_name}")

    cleaned = clean_html(fetched.html, fetched.source_url, mode=mode)
    pairs = build_fallback_pairs(cleaned.chunks)
    brief_summary = summarize_pairs(pairs, paper["title"], paper["summary"])
    output_path = build_page(paper, cleaned, pairs, brief_summary, fetched.source_url, "translating")
    report("已生成初始英文阅读页")

    if deploy:
        report("正在部署初始阅读页到 Cloudflare Pages")
        deploy_output()

    read_url = public_url_for(paper["arxiv_id"], output_path)
    return InitialPaperJobResult(
        paper=paper,
        read_url=read_url,
        output_path=output_path,
        brief_summary=brief_summary,
        cleaned=cleaned,
        source_url=fetched.source_url,
    )


def complete_translation_for_reader(
    initial: InitialPaperJobResult,
    *,
    deploy: bool = True,
    update_every: int = 4,
    on_update: TranslationUpdateCallback | None = None,
    progress: ProgressCallback | None = None,
) -> PaperJobResult:
    def report(message: str) -> None:
        if progress:
            progress(message)

    def handle_update(pairs: list[TranslationPair], done: int, total: int) -> None:
        if done >= total:
            return
        brief_summary = summarize_pairs(pairs, initial.paper["title"], initial.paper["summary"])
        output_path = build_page(initial.paper, initial.cleaned, pairs, brief_summary, initial.source_url, "translating")
        report(f"已更新翻译进度：{done}/{total}")
        if deploy:
            report(f"正在部署翻译进度：{done}/{total}")
            try:
                deploy_output()
            except UserFacingError as exc:
                report(f"翻译进度部署失败，继续翻译：{exc}")
        if on_update:
            on_update(
                PaperJobResult(
                    paper=initial.paper,
                    read_url=public_url_for(initial.paper["arxiv_id"], output_path),
                    output_path=output_path,
                    brief_summary=brief_summary,
                ),
                done,
                total,
            )

    report("正在翻译正文")
    pairs = translate_chunks_progressively(
        initial.cleaned.chunks,
        update_every=update_every,
        on_update=handle_update,
    )
    brief_summary = summarize_pairs(pairs, initial.paper["title"], initial.paper["summary"])
    output_path = build_page(initial.paper, initial.cleaned, pairs, brief_summary, initial.source_url, "completed")
    report("已用中文翻译覆盖同一阅读页")

    if deploy:
        report("正在部署翻译版阅读页到 Cloudflare Pages")
        deploy_output()

    read_url = public_url_for(initial.paper["arxiv_id"], output_path)
    return PaperJobResult(
        paper=initial.paper,
        read_url=read_url,
        output_path=output_path,
        brief_summary=brief_summary,
    )
