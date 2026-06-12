from __future__ import annotations

import re
import html as html_lib
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from .utils import collapse_whitespace


HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


SUMMARY_SECTION_KEYWORDS = {
    "abstract",
    "introduction",
    "method",
    "methods",
    "approach",
    "methodology",
    "experiment",
    "experiments",
    "evaluation",
    "results",
    "conclusion",
    "conclusions",
}


@dataclass
class TextChunk:
    section: str
    en: str
    html: str = ""
    kind: str = "text"


@dataclass
class CleanedPaper:
    title: str
    authors: list[str]
    abstract: str
    content_html: str
    references_html: str
    chunks: list[TextChunk]


def _remove_unwanted(soup: BeautifulSoup) -> None:
    for selector in [
        "script",
        "style",
        "noscript",
        "nav",
        "header",
        "footer",
        ".ltx_page_logo",
        ".ltx_page_navbar",
        ".ltx_dates",
        ".ltx_role_affiliation",
        ".ltx_bibliography .ltx_tag",
    ]:
        for tag in soup.select(selector):
            tag.decompose()


def _make_links_absolute(soup: BeautifulSoup, base_url: str) -> None:
    document_base = base_url.rstrip("/")
    directory_base = document_base + "/"
    base_name = urlparse(document_base).path.rstrip("/").rsplit("/", 1)[-1]
    for tag in soup.find_all(["img", "a", "source"]):
        attr = "href" if tag.name == "a" else "src"
        value = tag.get(attr)
        if value:
            if base_name and str(value).startswith(f"{base_name}/"):
                tag[attr] = urljoin(document_base, value)
            else:
                tag[attr] = urljoin(directory_base, value)


def _wrap_tables(soup: BeautifulSoup) -> None:
    for table in soup.find_all("table"):
        parent = table.parent
        if isinstance(parent, Tag) and "table-wrap" in parent.get("class", []):
            continue
        wrapper = soup.new_tag("div")
        wrapper["class"] = "table-wrap"
        table.wrap(wrapper)


def _extract_title(soup: BeautifulSoup) -> str:
    for selector in [".ltx_title", "h1.title", "h1", "title"]:
        tag = soup.select_one(selector)
        if tag:
            text = collapse_whitespace(tag.get_text(" ", strip=True))
            text = re.sub(r"^Title:\s*", "", text, flags=re.IGNORECASE)
            if text:
                return text
    return ""


def _extract_authors(soup: BeautifulSoup) -> list[str]:
    selectors = [".ltx_personname", ".authors a", ".authors", ".ltx_authors"]
    for selector in selectors:
        tags = soup.select(selector)
        names = [collapse_whitespace(tag.get_text(" ", strip=True)) for tag in tags]
        names = [name for name in names if name and "@" not in name]
        if names:
            if len(names) == 1 and "," in names[0]:
                return [part.strip() for part in names[0].split(",") if part.strip()]
            return names
    return []


def _extract_abstract(soup: BeautifulSoup) -> str:
    for selector in [".ltx_abstract", "blockquote.abstract", "section.abstract", "#abstract"]:
        tag = soup.select_one(selector)
        if tag:
            label = tag.find(class_=re.compile("tag|title|caption"))
            if label:
                label.extract()
            text = collapse_whitespace(tag.get_text(" ", strip=True))
            text = re.sub(r"^Abstract\.?\s*", "", text, flags=re.IGNORECASE)
            if text:
                return text
    return ""


def _is_reference_heading(text: str) -> bool:
    normalized = collapse_whitespace(text).lower()
    return normalized in {"references", "bibliography", "reference"}


def _is_conclusion_heading(text: str) -> bool:
    normalized = collapse_whitespace(text).lower()
    normalized = re.sub(r"^\d+(\.\d+)*\s*", "", normalized)
    return bool(re.search(r"\bconclusions?\b", normalized))


def _is_post_conclusion_tail(text: str) -> bool:
    normalized = collapse_whitespace(text).lower()
    tail_patterns = [
        r"^acknowledg(e)?ments?\b",
        r"^we (thank|are grateful to|would like to thank)\b",
        r"^the code (we used )?(is|will be)?\b",
        r"^code (is|will be)? available\b",
        r"\bgithub\.com\b",
        r"\bsupplementary material\b",
        r"\bdata availability\b",
    ]
    return any(re.search(pattern, normalized) for pattern in tail_patterns)


def _extract_tag_and_following(tag: Tag) -> list[str]:
    parts: list[str] = []
    current: Tag | None = tag
    while current is not None:
        next_sibling = current.find_next_sibling()
        parts.append(str(current.extract()))
        current = next_sibling
    return parts


def _tail_removal_block(tag: Tag, container: Tag) -> Tag:
    if tag.name in HEADING_TAGS:
        section = tag.find_parent("section")
        if section and section is not container:
            return section
        return tag
    parent = tag.parent
    while isinstance(parent, Tag) and parent is not container:
        if parent.name in {"div", "section", "article"}:
            return parent
        parent = parent.parent
    return tag


def _split_references(soup: BeautifulSoup) -> str:
    refs = []
    for selector in [".ltx_bibliography", "section.references", "#references"]:
        tag = soup.select_one(selector)
        if tag:
            _extract_tag_and_following(tag)
            break
    if refs:
        return "\n".join(refs)

    for heading in soup.find_all(["h2", "h3", "h4", "h5", "h6"]):
        if _is_reference_heading(heading.get_text(" ", strip=True)):
            _extract_tag_and_following(heading)
            return ""
    return ""


def _remove_post_conclusion_tail(container: Tag) -> None:
    in_conclusion = False
    for tag in list(container.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p"], recursive=True)):
        if tag.name in HEADING_TAGS:
            heading_text = collapse_whitespace(tag.get_text(" ", strip=True))
            if _is_conclusion_heading(heading_text):
                in_conclusion = True
                continue
            if in_conclusion:
                _extract_tag_and_following(_tail_removal_block(tag, container))
                return
        if tag.name == "p" and in_conclusion:
            text = collapse_whitespace(tag.get_text(" ", strip=True))
            if _is_post_conclusion_tail(text):
                _extract_tag_and_following(_tail_removal_block(tag, container))
                return


def _main_container(soup: BeautifulSoup) -> Tag:
    for selector in ["article", "main", ".ltx_document", "body"]:
        tag = soup.select_one(selector)
        if tag:
            return tag
    return soup


def _section_title_for(tag: Tag, current: str) -> str:
    if tag.name in HEADING_TAGS:
        return collapse_whitespace(tag.get_text(" ", strip=True)) or current
    parent = tag.find_parent(["section", "article"])
    if parent:
        heading = parent.find(["h1", "h2", "h3", "h4", "h5", "h6"])
        if heading:
            return collapse_whitespace(heading.get_text(" ", strip=True)) or current
    return current


def _is_inside_media(tag: Tag) -> bool:
    return bool(tag.find_parent(["figure", "table"]))


def _is_media_tag(tag: Tag) -> bool:
    if tag.name in {"figure", "table"}:
        return True
    if tag.name == "div" and "table-wrap" in tag.get("class", []):
        return True
    if tag.name == "img" and not tag.find_parent("figure"):
        return True
    if tag.name == "math" and not tag.find_parent(["p", "figure", "table"]):
        return True
    return False


def _iter_text_chunks(container: Tag, abstract: str) -> Iterable[TextChunk]:
    if abstract:
        abstract_html = f"<p>{html_lib.escape(abstract)}</p>"
        yield TextChunk(section="Abstract", en=abstract, html=abstract_html)

    current_section = ""
    in_conclusion = False
    for tag in container.find_all(
        ["h1", "h2", "h3", "h4", "h5", "h6", "p", "figure", "img", "div", "table", "math"],
        recursive=True,
    ):
        if tag.name in HEADING_TAGS:
            heading_text = collapse_whitespace(tag.get_text(" ", strip=True))
            if _is_reference_heading(heading_text):
                return
            if in_conclusion and not _is_conclusion_heading(heading_text):
                return
            current_section = heading_text
            if _is_conclusion_heading(current_section):
                in_conclusion = True
            continue
        if _is_media_tag(tag):
            if tag.find_parent("figure") and tag.name != "figure":
                continue
            if tag.name == "table" and tag.find_parent(class_="table-wrap"):
                continue
            yield TextChunk(
                section=_section_title_for(tag, current_section),
                en="",
                html=str(tag),
                kind="media",
            )
            continue
        if tag.name != "p" or _is_inside_media(tag):
            continue
        text = collapse_whitespace(tag.get_text(" ", strip=True))
        if len(text) < 60:
            continue
        if in_conclusion and _is_post_conclusion_tail(text):
            return
        yield TextChunk(section=_section_title_for(tag, current_section), en=text, html=str(tag))


def _normalized_section(section: str) -> str:
    normalized = collapse_whitespace(section).lower()
    return re.sub(r"^\d+(\.\d+)*\s*", "", normalized)


def _summary_text_budget(section: str) -> int:
    normalized = _normalized_section(section)
    if normalized == "abstract":
        return 1
    if re.search(r"\bintroduction\b", normalized):
        return 8
    if re.search(r"\bconclusions?\b", normalized):
        return 8
    if re.search(r"\b(method|approach|experiment|evaluation|result)\b", normalized):
        return 6
    return 4


def _summary_media_budget(section: str) -> int:
    normalized = _normalized_section(section)
    if re.search(r"\b(method|approach|experiment|evaluation|result|architecture)\b", normalized):
        return 3
    return 2


def _filter_chunks_for_mode(chunks: list[TextChunk], mode: str) -> list[TextChunk]:
    return chunks


def clean_html(html: str, base_url: str, mode: str = "summary") -> CleanedPaper:
    soup = BeautifulSoup(html, "lxml")
    _remove_unwanted(soup)
    _make_links_absolute(soup, base_url)
    _wrap_tables(soup)

    title = _extract_title(soup)
    authors = _extract_authors(soup)
    abstract = _extract_abstract(soup)
    references_html = _split_references(soup)
    container = _main_container(soup)
    _remove_post_conclusion_tail(container)

    for tag in container.find_all(True):
        allowed_attrs = {}
        if tag.get("class"):
            allowed_attrs["class"] = tag.get("class")
        if tag.get("id"):
            allowed_attrs["id"] = tag.get("id")
        if tag.name == "a" and tag.get("href"):
            allowed_attrs["href"] = tag.get("href")
        if tag.name == "img" and tag.get("src"):
            allowed_attrs["src"] = tag.get("src")
            if tag.get("alt"):
                allowed_attrs["alt"] = tag.get("alt")
        if tag.name in {"math", "mi", "mn", "mo", "msup", "msub", "mrow", "semantics", "annotation"}:
            allowed_attrs.update(tag.attrs)
        tag.attrs = allowed_attrs

    chunks = list(_iter_text_chunks(container, abstract))
    chunks = _filter_chunks_for_mode(chunks, mode)

    return CleanedPaper(
        title=title,
        authors=authors,
        abstract=abstract,
        content_html=str(container),
        references_html=references_html,
        chunks=chunks,
    )
