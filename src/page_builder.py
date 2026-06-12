from __future__ import annotations

import html
import re
import textwrap
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup, Tag
from rapidfuzz import fuzz

from .html_cleaner import CleanedPaper
from .translator import TranslationPair
from .utils import OUTPUT_PAPERS_DIR, collapse_whitespace, ensure_dirs, slug_for_file


MATH_PLACEHOLDER_RE = re.compile(r"\[MATH_(\d+)\]")
LOOSE_MATH_PLACEHOLDER_RE = re.compile(r"\\?\[\s*MATH\s*[_-]\s*(\d+)\s*\\?\]", re.IGNORECASE)
FULL_MATH_RE = re.compile(r"<math\b[\s\S]*?</math>", re.IGNORECASE)
MATH_TAG_RE = re.compile(r"</?math\b[^>]*>", re.IGNORECASE)
MATH_ATTR_ARTIFACT_RE = re.compile(
    r'\s*"?\s*(?:(?:class|display|id|intent|xref|alttext|encoding|stretchy|lspace|rspace)="[^"]*"\s*)+',
    re.IGNORECASE,
)
MATHML_TAG_RE = re.compile(
    r"</?(?:semantics|annotation(?:-xml)?|mrow|mi|mn|mo|msub|msup|msubsup|mover|munder|munderover|mtable|mtr|mtd|mpadded|mspace|mtext|apply|ci|csymbol|times|eq|minus|plus|divide|share|list)\b[^>]*>",
    re.IGNORECASE,
)
ENCODED_TAG_RE = re.compile(r"&lt;/?[a-z][^&]*(?:&gt;|>)", re.IGNORECASE)


def _read_template(name: str) -> str:
    template_path = Path(__file__).resolve().parents[1] / "templates" / name
    return template_path.read_text(encoding="utf-8")


def _render_pairs(pairs: list[TranslationPair]) -> str:
    blocks = []
    last_section = None
    for pair in pairs:
        section_html = ""
        if pair.section and pair.section != last_section:
            section_html = f'<h3 class="read-section">{html.escape(pair.section)}</h3>'
            last_section = pair.section
        if pair.kind == "media":
            blocks.append(section_html + f'<div class="media-block">{pair.html}</div>')
            continue
        en_html = (
            f'<div class="en original-fragment">{pair.html}</div>'
            if pair.html
            else f'<p class="en">{html.escape(pair.en)}</p>'
        )
        zh_html = (
            f'<p class="zh">{_render_zh_with_math(pair.zh, pair.html)}</p>'
            if pair.zh
            else '<p class="zh muted">未启用翻译，显示英文原文。</p>'
        )
        blocks.append(
            section_html
            + '<div class="sentence-pair">'
            + en_html
            + zh_html
            + "</div>"
        )
    return "\n".join(blocks)


def _render_inline_translated_html(content_html: str, pairs: list[TranslationPair]) -> str:
    soup = BeautifulSoup(content_html, "lxml")
    text_pairs = [pair for pair in pairs if pair.kind == "text"]
    pair_index = 0

    for paragraph in soup.find_all("p"):
        text = _paragraph_text_with_math_placeholders(paragraph)
        if len(text) < 60:
            continue
        match_index = _find_matching_pair(text, text_pairs, pair_index)
        if match_index is None:
            continue
        pair = text_pairs[match_index]
        if not pair.zh:
            pair_index = match_index + 1
            continue

        combined_zh = [pair.zh]
        source_html = pair.html or str(paragraph)
        pair_index = match_index + 1
        if pair.html:
            while pair_index < len(text_pairs) and text_pairs[pair_index].html == pair.html:
                if text_pairs[pair_index].zh:
                    combined_zh.append(text_pairs[pair_index].zh)
                pair_index += 1

        translation = soup.new_tag("div")
        translation["class"] = "zh-inline"
        fragment = BeautifulSoup(_render_zh_with_math(" ".join(combined_zh), source_html), "html.parser")
        for child in list(fragment.contents):
            translation.append(child)
        paragraph.insert_after(translation)

    for tag in soup.select(".ltx_title, .ltx_authors"):
        tag.decompose()
    if soup.body:
        return soup.body.decode_contents()
    return str(soup)


def _find_matching_pair(text: str, pairs: list[TranslationPair], start_index: int) -> int | None:
    if start_index >= len(pairs):
        return None
    search_end = min(len(pairs), start_index + 12)
    best_index = None
    best_score = 0
    for index in range(start_index, search_end):
        score = fuzz.token_set_ratio(text, pairs[index].en)
        if score > best_score:
            best_index = index
            best_score = score
    if best_score >= 78:
        return best_index
    return None


def _paragraph_text_with_math_placeholders(paragraph: Tag) -> str:
    soup = BeautifulSoup(str(paragraph), "lxml")
    math_index = 0
    for math in soup.find_all("math"):
        math_index += 1
        math.replace_with(f" [MATH_{math_index}] ")
    return collapse_whitespace(soup.get_text(" ", strip=True))


def _math_candidates(math: Tag) -> list[str]:
    candidates: list[str] = []
    annotation = math.find("annotation", attrs={"encoding": "application/x-tex"}) or math.find("annotation")
    for value in [
        annotation.get_text(" ", strip=True) if annotation else "",
        str(math.get("alttext") or ""),
    ]:
        value = collapse_whitespace(value)
        if not value:
            continue
        variants = {
            value,
            value.replace(" ", ""),
            value.replace("\\,", ""),
            value.replace("\\!", ""),
            value.replace("\\left", "").replace("\\right", ""),
        }
        for candidate in variants:
            if _is_safe_math_candidate(candidate):
                candidates.append(candidate)
    return sorted(set(candidates), key=len, reverse=True)


def _is_safe_math_candidate(value: str) -> bool:
    value = value.strip()
    if len(value) < 2:
        return False
    if "\\" in value:
        return True
    if any(marker in value for marker in ("_{", "^{", "_", "^", "\\", "mathbf", "mathcal", "mathrm")):
        return True
    return len(value) >= 5 and bool(re.search(r"[=+\-*/∑∏√≤≥≈]", value))


def _math_inline_html(math: Tag) -> str:
    soup = BeautifulSoup(str(math), "html.parser")
    clone = soup.find("math")
    if clone is None:
        return ""

    for tag in [clone, *clone.find_all(True)]:
        for attr in ["id", "xref"]:
            tag.attrs.pop(attr, None)

    classes = clone.get("class") or []
    if isinstance(classes, str):
        classes = classes.split()
    if "translated-math" not in classes:
        classes.append("translated-math")
    clone["class"] = classes
    clone["display"] = "inline"
    return str(clone)


def _strip_math_attribute_artifacts(text: str) -> str:
    cleaned = html.unescape(text)
    cleaned = FULL_MATH_RE.sub(" ", cleaned)
    cleaned = MATH_TAG_RE.sub(" ", cleaned)
    cleaned = MATHML_TAG_RE.sub(" ", cleaned)
    cleaned = ENCODED_TAG_RE.sub(" ", cleaned)
    cleaned = MATH_ATTR_ARTIFACT_RE.sub(" ", cleaned)
    cleaned = re.sub(r'\s*"[^"]*"\s*>', " ", cleaned)
    cleaned = re.sub(r"\s*(?:</?[^>]+>)\s*", " ", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+([，。；：、,.!?])", r"\1", cleaned)
    return cleaned.strip()


def _normalize_translated_math_placeholders(text: str, source_html: str) -> str:
    if not source_html:
        return text

    soup = BeautifulSoup(source_html, "lxml")
    math_tags = soup.find_all("math")
    if not math_tags:
        return text

    normalized = html.unescape(text)
    normalized = LOOSE_MATH_PLACEHOLDER_RE.sub(lambda match: f"[MATH_{int(match.group(1))}]", normalized)
    existing_indices = [int(match.group(1)) for match in MATH_PLACEHOLDER_RE.finditer(normalized)]
    has_placeholders = bool(existing_indices)
    math_index = 0

    def replace_math_tag(match: re.Match[str]) -> str:
        nonlocal math_index
        if has_placeholders:
            return " "
        math_index += 1
        if math_index <= len(math_tags):
            return f" [MATH_{math_index}] "
        return " "

    normalized = FULL_MATH_RE.sub(replace_math_tag, normalized)
    if not has_placeholders and "[MATH_" not in normalized:
        normalized = MATH_TAG_RE.sub(replace_math_tag, normalized)

    replacements: list[tuple[str, str]] = []
    for index, math in enumerate(math_tags, 1):
        placeholder = f"[MATH_{index}]"
        for candidate in _math_candidates(math):
            replacements.append((candidate, placeholder))

    if replacements:
        parts = MATH_PLACEHOLDER_RE.split(normalized)
        rebuilt: list[str] = []
        for part_index, part in enumerate(parts):
            if part_index % 2 == 1:
                rebuilt.append(f"[MATH_{int(part)}]")
                continue
            for candidate, placeholder in sorted(replacements, key=lambda item: len(item[0]), reverse=True):
                part = part.replace(candidate, placeholder)
            rebuilt.append(part)
        normalized = "".join(rebuilt)

    return normalized


def _render_zh_with_math(text: str, source_html: str) -> str:
    text = _normalize_translated_math_placeholders(text, source_html)
    rendered = html.escape(_strip_math_attribute_artifacts(text))
    if not source_html:
        return rendered

    soup = BeautifulSoup(source_html, "lxml")
    math_tags = [_math_inline_html(math) for math in soup.find_all("math")]
    for index, math_html in enumerate(math_tags, 1):
        if not math_html:
            continue
        placeholder = f"[MATH_{index}]"
        if placeholder in rendered:
            rendered = rendered.replace(placeholder, math_html)
    return MATH_PLACEHOLDER_RE.sub("", rendered)


def _nav_label(text: str, max_length: int = 44) -> str:
    label = collapse_whitespace(text)
    if len(label) <= max_length:
        return label
    return label[: max_length - 1].rstrip() + "..."


def _with_reader_nav(content_html: str) -> tuple[str, str]:
    soup = BeautifulSoup(content_html, "lxml")
    nav_items = [
        ("paper-top", "顶部"),
        ("paper-summary", "速读"),
        ("paper-reading", "正文"),
    ]
    section_index = 0
    seen_ids = set()

    for heading in soup.select(".ltx_title_section, .ltx_title_appendix, .read-section, h2, h3"):
        text = collapse_whitespace(heading.get_text(" ", strip=True))
        if not text or text in {"双语阅读", "通勤速读"}:
            continue
        section_index += 1
        existing_id = str(heading.get("id") or "")
        anchor_id = existing_id or f"section-{section_index}"
        while anchor_id in seen_ids:
            section_index += 1
            anchor_id = f"section-{section_index}"
        seen_ids.add(anchor_id)
        heading["id"] = anchor_id
        nav_items.append((anchor_id, _nav_label(text)))
        if len(nav_items) >= 15:
            break

    if soup.body:
        updated_content = soup.body.decode_contents()
    else:
        updated_content = str(soup)

    nav_html = (
        '<nav class="reader-nav" aria-label="快速滚动">'
        '<button class="reader-scroll-button" type="button" aria-label="拖动快速滚动">↕</button>'
        '</nav>'
        '<script>'
        '(function(){'
        'var nav=document.querySelector(".reader-nav");'
        'var button=document.querySelector(".reader-scroll-button");'
        'if(!nav||!button)return;'
        'var root=document.documentElement;'
        'var dragging=false;'
        'var startY=0;'
        'var moved=false;'
        'var savedScrollBehavior="";'
        'var hideTimer=0;'
        'function maxScroll(){return Math.max(1,document.documentElement.scrollHeight-window.innerHeight);}'
        'function track(){var margin=Math.max(56,Math.min(96,window.innerHeight*0.12));return{top:margin,bottom:window.innerHeight-margin};}'
        'function clamp(value,min,max){return Math.min(max,Math.max(min,value));}'
        'function setButtonCenter(y){var t=track();var h=nav.offsetHeight||56;nav.style.top=String(clamp(y,t.top,t.bottom)-h/2)+"px";}'
        'function updatePosition(){var t=track();setButtonCenter(t.top+(window.scrollY/maxScroll())*(t.bottom-t.top));}'
        'function hideNav(){clearTimeout(hideTimer);if(!dragging)document.body.classList.remove("reader-nav-visible");}'
        'function revealNav(){clearTimeout(hideTimer);if(window.scrollY<=80&&!dragging){hideNav();return;}document.body.classList.add("reader-nav-visible");if(!dragging)hideTimer=window.setTimeout(hideNav,900);}'
        'function scrollFromClientY(y){var t=track();var center=clamp(y,t.top,t.bottom);var ratio=(center-t.top)/Math.max(1,t.bottom-t.top);setButtonCenter(center);window.scrollTo(0,maxScroll()*ratio);}'
        'function update(){updatePosition();if(dragging){document.body.classList.add("reader-nav-visible");return;}revealNav();}'
        'button.addEventListener("pointerdown",function(event){dragging=true;moved=false;startY=event.clientY;savedScrollBehavior=root.style.scrollBehavior;root.style.scrollBehavior="auto";button.setPointerCapture(event.pointerId);document.body.classList.add("reader-fast-dragging");scrollFromClientY(event.clientY);revealNav();event.preventDefault();});'
        'button.addEventListener("pointermove",function(event){if(!dragging)return;if(Math.abs(event.clientY-startY)>3)moved=true;scrollFromClientY(event.clientY);event.preventDefault();});'
        'function stopDrag(event){if(!dragging)return;dragging=false;root.style.scrollBehavior=savedScrollBehavior;try{button.releasePointerCapture(event.pointerId);}catch(error){}document.body.classList.remove("reader-fast-dragging");updatePosition();revealNav();event.preventDefault();}'
        'button.addEventListener("pointerup",stopDrag);'
        'button.addEventListener("pointercancel",stopDrag);'
        'button.addEventListener("click",function(event){if(moved){event.preventDefault();return;}window.scrollTo({top:Math.min(maxScroll(),window.scrollY+window.innerHeight*0.82),behavior:"smooth"});});'
        'window.addEventListener("scroll",update,{passive:true});'
        'window.addEventListener("resize",function(){updatePosition();});'
        'window.addEventListener("wheel",revealNav,{passive:true});'
        'window.addEventListener("touchmove",revealNav,{passive:true});'
        'updatePosition();'
        'hideNav();'
        '})();'
        '</script>'
    )
    return updated_content, nav_html


def _cell_text(cell: Tag) -> str:
    soup = BeautifulSoup(str(cell), "lxml")
    for math in soup.find_all("math"):
        annotation = math.find("annotation")
        replacement = ""
        if annotation:
            replacement = annotation.get_text(" ", strip=True)
        elif math.get("alttext"):
            replacement = str(math.get("alttext"))
        else:
            replacement = math.get_text(" ", strip=True)
        math.replace_with(f" {replacement} ")
    return collapse_whitespace(soup.get_text(" ", strip=True))


def _table_rows(table: Tag) -> list[list[str]]:
    rows: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells = tr.find_all(["th", "td"], recursive=False)
        if not cells:
            cells = tr.find_all(["th", "td"])
        row = [_cell_text(cell) for cell in cells]
        if any(row):
            rows.append(row)
    return rows


def _svg_for_table(rows: list[list[str]]) -> str:
    if not rows:
        rows = [["Empty table"]]
    columns = max(len(row) for row in rows)
    cell_width = 220
    padding_x = 12
    line_height = 18
    header_fill = "#eef3f6"
    body_fill = "#ffffff"
    stroke = "#d9e0e5"

    normalized_rows: list[list[list[str]]] = []
    row_heights: list[int] = []
    for row in rows:
        padded = row + [""] * (columns - len(row))
        wrapped_cells = [
            textwrap.wrap(cell, width=28, break_long_words=False, break_on_hyphens=False) or [""]
            for cell in padded
        ]
        normalized_rows.append(wrapped_cells)
        max_lines = max(len(lines) for lines in wrapped_cells)
        row_heights.append(max(38, 14 + max_lines * line_height))

    width = columns * cell_width
    height = sum(row_heights)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<style>text{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",Arial,sans-serif;font-size:14px;fill:#1f2933}</style>',
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="#fff"/>',
    ]
    y = 0
    for row_index, wrapped_cells in enumerate(normalized_rows):
        row_height = row_heights[row_index]
        fill = header_fill if row_index == 0 else body_fill
        x = 0
        for lines in wrapped_cells:
            parts.append(
                f'<rect x="{x}" y="{y}" width="{cell_width}" height="{row_height}" fill="{fill}" stroke="{stroke}" stroke-width="1"/>'
            )
            text_y = y + 22
            escaped_lines = [html.escape(line) for line in lines[:8]]
            if len(lines) > 8:
                escaped_lines[-1] = escaped_lines[-1] + "..."
            parts.append(f'<text x="{x + padding_x}" y="{text_y}">')
            for line_index, line in enumerate(escaped_lines):
                dy = 0 if line_index == 0 else line_height
                parts.append(f'<tspan x="{x + padding_x}" dy="{dy}">{line}</tspan>')
            parts.append("</text>")
            x += cell_width
        y += row_height
    parts.append("</svg>")
    return "\n".join(parts)


def _replace_tables_with_images(rendered: str, output_path: Path, arxiv_id: str) -> str:
    soup = BeautifulSoup(rendered, "lxml")
    asset_dir = output_path.parent / "assets" / slug_for_file(arxiv_id)
    asset_dir.mkdir(parents=True, exist_ok=True)
    table_index = 0

    for table in list(soup.find_all("table")):
        if table.parent is None:
            continue
        if table.find("math"):
            continue
        rows = _table_rows(table)
        if not rows:
            continue
        table_index += 1
        filename = f"table_{table_index:03d}.svg"
        svg_path = asset_dir / filename
        svg_path.write_text(_svg_for_table(rows), encoding="utf-8")
        rel_path = f"assets/{slug_for_file(arxiv_id)}/{filename}"

        figure = soup.new_tag("figure")
        figure["class"] = "table-image"
        img = soup.new_tag("img")
        img["src"] = rel_path
        img["alt"] = f"Table {table_index}"
        figure.append(img)

        wrapper = table.find_parent(class_="table-wrap")
        if wrapper is not None:
            wrapper.replace_with(figure)
        else:
            table.replace_with(figure)

    return str(soup)


def _extension_for_image(url: str, content_type: str) -> str:
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}:
        return suffix
    if "svg" in content_type:
        return ".svg"
    if "jpeg" in content_type or "jpg" in content_type:
        return ".jpg"
    if "webp" in content_type:
        return ".webp"
    if "gif" in content_type:
        return ".gif"
    return ".png"


def _localize_remote_images(rendered: str, output_path: Path, arxiv_id: str) -> str:
    soup = BeautifulSoup(rendered, "lxml")
    asset_dir = output_path.parent / "assets" / slug_for_file(arxiv_id)
    asset_dir.mkdir(parents=True, exist_ok=True)
    image_index = 0
    seen: dict[str, str] = {}

    for img in soup.find_all("img"):
        src = img.get("src") or ""
        if not src.startswith(("http://", "https://")):
            continue
        if src in seen:
            img["src"] = seen[src]
            continue
        try:
            response = requests.get(
                src,
                headers={"User-Agent": "arxiv-mobile-reader/0.1"},
                timeout=20,
            )
            response.raise_for_status()
        except Exception as exc:
            print(f"[page-builder] image download failed: {src}: {exc}", flush=True)
            continue

        image_index += 1
        extension = _extension_for_image(src, response.headers.get("content-type", ""))
        filename = f"image_{image_index:03d}{extension}"
        image_path = asset_dir / filename
        image_path.write_bytes(response.content)
        rel_path = f"assets/{slug_for_file(arxiv_id)}/{filename}"
        seen[src] = rel_path
        img["src"] = rel_path

    return str(soup)


def build_page(
    paper: dict,
    cleaned: CleanedPaper,
    pairs: list[TranslationPair],
    brief_summary: str,
    source_url: str,
    translation_status: str = "completed",
) -> Path:
    ensure_dirs()
    style = _read_template("style.css")
    template = _read_template("mobile_paper.html")
    arxiv_id = paper["arxiv_id"]
    output_path = OUTPUT_PAPERS_DIR / f"{slug_for_file(arxiv_id)}.html"

    title = cleaned.title or paper["title"]
    authors = cleaned.authors or paper.get("authors", [])
    references_section = ""
    status_html = ""
    if translation_status == "translating":
        status_html = (
            '<section class="paper-card status-card status-translating">'
            "<strong>翻译进行中</strong>"
            "<p>当前页面已可阅读英文原文。中文翻译完成后会覆盖同一链接，刷新页面即可查看。</p>"
            "</section>"
        )
    elif translation_status == "disabled":
        status_html = (
            '<section class="paper-card status-card">'
            "<strong>未启用翻译</strong>"
            "<p>当前页面仅包含英文原文。</p>"
            "</section>"
        )
    if cleaned.references_html:
        references_section = (
            '<section class="paper-card references-card">'
            "<details>"
            "<summary>参考文献</summary>"
            f"{cleaned.references_html}"
            "</details>"
            "</section>"
        )
    pair_html = _render_inline_translated_html(cleaned.content_html, pairs)
    pair_html, reader_nav_html = _with_reader_nav(pair_html)
    original_html = cleaned.content_html

    rendered = template.format(
        style=style,
        title=html.escape(title),
        arxiv_id=html.escape(arxiv_id),
        authors=html.escape(", ".join(authors)),
        published=html.escape(paper.get("published") or ""),
        abs_url=html.escape(paper.get("abs_url") or f"https://arxiv.org/abs/{arxiv_id}"),
        pdf_url=html.escape(paper.get("pdf_url") or f"https://arxiv.org/pdf/{arxiv_id}"),
        source_url=html.escape(source_url),
        brief_summary=html.escape(brief_summary),
        status_html=status_html,
        bilingual_html=pair_html,
        references_section=references_section,
        reader_nav_html=reader_nav_html,
    )
    rendered = _localize_remote_images(rendered, output_path, arxiv_id)
    output_path.write_text(rendered, encoding="utf-8")
    return output_path
