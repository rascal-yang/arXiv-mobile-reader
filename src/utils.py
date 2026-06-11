from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_RAW_DIR = PROJECT_ROOT / "data" / "raw"
OUTPUT_PAPERS_DIR = PROJECT_ROOT / "output" / "papers"


class UserFacingError(RuntimeError):
    """An error that can be shown directly to CLI users."""


def ensure_dirs() -> None:
    DATA_RAW_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_PAPERS_DIR.mkdir(parents=True, exist_ok=True)


def normalize_arxiv_id(value: str) -> str:
    text = value.strip()
    text = re.sub(r"^https?://arxiv\.org/(abs|pdf|html)/", "", text)
    text = re.sub(r"^arXiv:", "", text, flags=re.IGNORECASE)
    text = text.removesuffix(".pdf")
    text = text.strip("/")
    return text


def is_arxiv_id(value: str) -> bool:
    text = normalize_arxiv_id(value)
    modern = r"^\d{4}\.\d{4,5}(v\d+)?$"
    legacy = r"^[a-z-]+(\.[A-Z]{2})?/\d{7}(v\d+)?$"
    return bool(re.match(modern, text) or re.match(legacy, text))


def strip_version(arxiv_id: str) -> str:
    return re.sub(r"v\d+$", "", arxiv_id)


def collapse_whitespace(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def first_non_empty(values: Iterable[str]) -> str:
    for value in values:
        cleaned = collapse_whitespace(value)
        if cleaned:
            return cleaned
    return ""


def slug_for_file(arxiv_id: str) -> str:
    return arxiv_id.replace("/", "_")
