from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Callable, Iterable

from bs4 import BeautifulSoup
from openai import OpenAI

from .html_cleaner import TextChunk
from .utils import UserFacingError, collapse_whitespace


SYSTEM_PROMPT = """你是科研论文翻译助手。
请把英文论文内容翻译成中文。
要求：
1. 保留术语准确性
2. 不要省略公式编号、变量名、引用编号
3. 不要胡乱改写实验结论
4. 中文适合手机阅读
5. 公式只允许使用 [MATH_1]、[MATH_2] 这类占位符表示；中文译文 zh 中必须原样保留占位符，不要翻译、删除、改写，也不要把占位符展开成 LaTeX、MathML、$...$ 或 \\(...\\)
6. 输出 JSON 数组，每项包含 en 和 zh"""

DEFAULT_LLM_BASE_URL = "https://api.deepseek.com"


@dataclass
class TranslationPair:
    section: str
    en: str
    zh: str
    html: str = ""
    kind: str = "text"


@dataclass
class LLMConfig:
    name: str
    api_key: str
    model: str
    base_url: str | None = None
    reasoning_effort: str | None = None
    thinking_enabled: bool = False


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "enabled"}


def _llm_config_from_env() -> LLMConfig:
    api_key = os.getenv("LLM_API_KEY")
    model = os.getenv("LLM_MODEL")
    if not api_key or not model:
        raise UserFacingError(
            "缺少 LLM_API_KEY/LLM_MODEL。请在 .env 中配置 DeepSeek 官方接口，或使用 --no-translate。"
        )
    return LLMConfig(
        name="llm",
        api_key=api_key,
        model=model,
        base_url=os.getenv("LLM_BASE_URL") or DEFAULT_LLM_BASE_URL,
        reasoning_effort=os.getenv("LLM_REASONING_EFFORT") or None,
        thinking_enabled=_env_bool("LLM_ENABLE_THINKING", default=False),
    )


def _split_long_text(text: str, max_chars: int = 1800) -> list[str]:
    text = collapse_whitespace(text)
    if len(text) <= max_chars:
        return [text]
    parts = re.split(r"(?<=[.!?])\s+", text)
    chunks: list[str] = []
    current = ""
    for part in parts:
        if len(current) + len(part) + 1 > max_chars and current:
            chunks.append(current)
            current = part
        else:
            current = f"{current} {part}".strip()
    if current:
        chunks.append(current)
    return chunks


def _expanded_chunks(chunks: Iterable[TextChunk]) -> list[TextChunk]:
    expanded: list[TextChunk] = []
    for chunk in chunks:
        if chunk.kind != "text" or not chunk.en:
            expanded.append(chunk)
            continue
        source_text = _text_with_math_placeholders(chunk)
        parts = _split_long_text(source_text)
        for text in parts:
            expanded.append(
                TextChunk(
                    section=chunk.section,
                    en=text,
                    html=chunk.html,
                    kind=chunk.kind,
                )
            )
    return expanded


def _batched_chunks(chunks: Iterable[TextChunk], max_batch_chars: int = 4200) -> list[list[TextChunk]]:
    batches: list[list[TextChunk]] = []
    current: list[TextChunk] = []
    current_len = 0
    for chunk in chunks:
        if chunk.kind != "text" or not chunk.en:
            continue

        chunk_len = len(chunk.en)
        if current and current_len + chunk_len > max_batch_chars:
            batches.append(current)
            current = []
            current_len = 0
        current.append(chunk)
        current_len += chunk_len
    if current:
        batches.append(current)
    return batches


def _batched_chunks_by_count(
    chunks: Iterable[TextChunk],
    max_batch_items: int = 4,
    max_batch_chars: int = 4200,
) -> list[list[TextChunk]]:
    batches: list[list[TextChunk]] = []
    current: list[TextChunk] = []
    current_len = 0
    for chunk in chunks:
        if chunk.kind != "text" or not chunk.en:
            continue

        chunk_len = len(chunk.en)
        if current and (len(current) >= max_batch_items or current_len + chunk_len > max_batch_chars):
            batches.append(current)
            current = []
            current_len = 0
        current.append(chunk)
        current_len += chunk_len
    if current:
        batches.append(current)
    return batches


def _parse_json_array(content: str) -> list[dict[str, str]]:
    content = content.strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        match = re.search(r"\[[\s\S]*\]", content)
        if not match:
            raise
        parsed = json.loads(match.group(0))
    if not isinstance(parsed, list):
        raise ValueError("LLM output is not a JSON array")
    return parsed


def _text_with_math_placeholders(chunk: TextChunk) -> str:
    if not chunk.html:
        return chunk.en
    if "[MATH_" in chunk.en:
        return chunk.en
    soup = BeautifulSoup(chunk.html, "lxml")
    math_index = 0
    for math in soup.find_all("math"):
        math_index += 1
        math.replace_with(f" [MATH_{math_index}] ")
    text = collapse_whitespace(soup.get_text(" ", strip=True))
    return text or chunk.en


def _translate_batch(config: LLMConfig, payload: list[dict[str, str]]) -> list[dict[str, str]]:
    client = OpenAI(api_key=config.api_key, base_url=config.base_url)
    request_kwargs = {
        "model": config.model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    "请逐段翻译以下 JSON 数组，保持数组长度和 en 原文不变。"
                    "如果 en 中有 [MATH_1]、[MATH_2] 这类占位符，zh 必须原样保留这些占位符。"
                    "不要输出裸 LaTeX、MathML、$...$ 或 \\(...\\) 公式；公式位置只保留对应 [MATH_n]。"
                    "输出 JSON 数组，每项包含 en 和 zh：\n"
                    + json.dumps(payload, ensure_ascii=False)
                ),
            },
        ],
    }
    if config.reasoning_effort:
        request_kwargs["reasoning_effort"] = config.reasoning_effort
    if config.thinking_enabled:
        request_kwargs["extra_body"] = {"thinking": {"type": "enabled"}}

    response = client.chat.completions.create(**request_kwargs)
    content = response.choices[0].message.content or ""
    return _parse_json_array(content)


def _translate_payload(config: LLMConfig, payload: list[dict[str, str]]) -> list[dict[str, str]]:
    try:
        return _translate_batch(config, payload)
    except Exception as exc:
        raise UserFacingError(f"LLM 翻译失败：{config.name}({config.model})：{exc}") from exc


def _translation_pair_from_item(source: TextChunk, item: dict[str, str]) -> TranslationPair:
    return TranslationPair(
        section=source.section,
        en=collapse_whitespace(str(item.get("en") or source.en)),
        zh=collapse_whitespace(str(item.get("zh") or "")),
        html=source.html,
        kind=source.kind,
    )


def _ordered_pairs_from_translated(
    expanded: list[TextChunk],
    translated_text_pairs: list[TranslationPair],
) -> list[TranslationPair]:
    ordered_pairs: list[TranslationPair] = []
    text_index = 0
    for chunk in expanded:
        if chunk.kind == "media":
            ordered_pairs.append(
                TranslationPair(section=chunk.section, en="", zh="", html=chunk.html, kind="media")
            )
            continue
        if not chunk.en:
            continue
        if text_index < len(translated_text_pairs):
            ordered_pairs.append(translated_text_pairs[text_index])
        else:
            ordered_pairs.append(
                TranslationPair(
                    section=chunk.section,
                    en=chunk.en,
                    zh="",
                    html=chunk.html,
                    kind=chunk.kind,
                )
            )
        text_index += 1
    return ordered_pairs


def translate_chunks(chunks: list[TextChunk]) -> list[TranslationPair]:
    if not chunks:
        return []

    config = _llm_config_from_env()
    translated_text_pairs: list[TranslationPair] = []
    expanded = _expanded_chunks(chunks)
    text_chunks = [chunk for chunk in expanded if chunk.kind == "text" and chunk.en]
    batches = _batched_chunks(text_chunks)

    for batch in batches:
        payload = [{"section": item.section, "en": _text_with_math_placeholders(item)} for item in batch]
        translated = _translate_payload(config, payload)

        for source, item in zip(batch, translated):
            translated_text_pairs.append(_translation_pair_from_item(source, item))

    return _ordered_pairs_from_translated(expanded, translated_text_pairs)


def translate_chunks_progressively(
    chunks: list[TextChunk],
    *,
    update_every: int = 4,
    on_update: Callable[[list[TranslationPair], int, int], None] | None = None,
) -> list[TranslationPair]:
    if not chunks:
        return []

    config = _llm_config_from_env()
    translated_text_pairs: list[TranslationPair] = []
    expanded = _expanded_chunks(chunks)
    text_chunks = [chunk for chunk in expanded if chunk.kind == "text" and chunk.en]
    batches = _batched_chunks_by_count(text_chunks, max_batch_items=update_every)
    total_text_chunks = len(text_chunks)

    for batch in batches:
        payload = [{"section": item.section, "en": _text_with_math_placeholders(item)} for item in batch]
        translated = _translate_payload(config, payload)

        for source, item in zip(batch, translated):
            translated_text_pairs.append(_translation_pair_from_item(source, item))

        ordered_pairs = _ordered_pairs_from_translated(expanded, translated_text_pairs)
        if on_update:
            on_update(ordered_pairs, len(translated_text_pairs), total_text_chunks)

    return _ordered_pairs_from_translated(expanded, translated_text_pairs)


def build_fallback_pairs(chunks: list[TextChunk]) -> list[TranslationPair]:
    return [
        TranslationPair(
            section=chunk.section,
            en=chunk.en,
            zh="",
            html=chunk.html,
            kind=chunk.kind,
        )
        for chunk in chunks
    ]


def summarize_pairs(pairs: list[TranslationPair], title: str, abstract: str) -> str:
    abstract_zh = [pair.zh for pair in pairs if pair.zh and pair.section == "Abstract"]
    other_zh = [pair.zh for pair in pairs if pair.zh and pair.section != "Abstract"]
    zh_text = " ".join(abstract_zh or other_zh)
    if zh_text:
        sentences = re.split(r"(?<=[。！？；])\s*", zh_text)
        sentences = [sentence.strip() for sentence in sentences if sentence.strip()]
        summary = "".join(sentences[:5]) if sentences else zh_text
        return summary[:520]
    if abstract:
        return "未启用翻译，无法生成中文摘要速读。请在阅读页查看英文摘要和原文内容。"
    return f"未启用翻译，无法生成中文摘要速读。论文标题：{title}"
