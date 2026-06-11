from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from .utils import DATA_RAW_DIR, UserFacingError, ensure_dirs, slug_for_file


USER_AGENT = (
    "arxiv-mobile-reader/0.1 "
    "(personal reading tool; contact: https://github.com/local/arxiv-mobile-reader)"
)


@dataclass
class FetchedHtml:
    arxiv_id: str
    source_url: str
    source_name: str
    html: str
    raw_path: str


def _has_paper_body(html: str) -> bool:
    soup = BeautifulSoup(html, "lxml")
    body_text = soup.get_text(" ", strip=True)
    if len(body_text) < 800:
        return False
    selectors = [
        "article",
        "main",
        ".ltx_document",
        ".ltx_para",
        "section",
        "h1",
    ]
    return any(soup.select_one(selector) for selector in selectors)


def _fetch_url(url: str) -> str:
    response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=20)
    response.raise_for_status()
    return response.text


def fetch_html(arxiv_id: str) -> FetchedHtml:
    ensure_dirs()
    sources = [
        ("arxiv", f"https://arxiv.org/html/{arxiv_id}"),
        ("ar5iv", f"https://ar5iv.labs.arxiv.org/html/{arxiv_id}"),
    ]
    errors: list[str] = []

    for source_name, url in sources:
        try:
            html = _fetch_url(url)
            if not _has_paper_body(html):
                raise UserFacingError("页面不像论文正文")
            raw_path = DATA_RAW_DIR / f"{slug_for_file(arxiv_id)}.html"
            raw_path.write_text(html, encoding="utf-8")
            return FetchedHtml(
                arxiv_id=arxiv_id,
                source_url=url,
                source_name=source_name,
                html=html,
                raw_path=str(raw_path),
            )
        except Exception as exc:
            errors.append(f"{source_name} 失败：{exc}")

    joined = "\n".join(errors)
    raise UserFacingError(
        "无法获取论文 HTML。官方 arXiv HTML 和 ar5iv 都失败了，第一版不做 PDF 解析。\n"
        f"{joined}"
    )


def absolute_url(base_url: str, maybe_relative: str) -> str:
    return urljoin(base_url.rstrip("/") + "/", maybe_relative)
