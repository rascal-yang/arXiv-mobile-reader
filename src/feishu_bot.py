from __future__ import annotations

import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from dotenv import load_dotenv

from .feishu_app import FeishuAppClient
from .paper_discovery import DiscoveryCandidate, discover_papers
from .paper_job import (
    InitialPaperJobResult,
    PaperJobResult,
    complete_translation_for_reader,
    generate_initial_reader,
    generate_paper_reader,
)
from .utils import UserFacingError, collapse_whitespace, is_arxiv_id


AT_TAG_RE = re.compile(r"<at\b[^>]*>.*?</at>", re.IGNORECASE)
AT_TOKEN_RE = re.compile(r"@_user_\d+|@_all\b|@all\b", re.IGNORECASE)

HELP_TEXT = """把论文标题或 arXiv ID 发给我，我会生成手机阅读版。

私聊：直接发送 2401.12345，或发送论文标题后按候选结果确认
群聊：@机器人 2401.12345，或 @机器人 论文标题
领域关键词：impact 具身智能 vla

可选：
--no-translate 只生成英文阅读页

多轮检索：
确认 1
确认2
取消
换一批
更偏 VLA
加上 2025

如果候选结果不合适，直接发送新的论文标题、arXiv ID 或线索即可重新检索。"""


@dataclass
class IncomingMessage:
    message_id: str
    chat_id: str
    sender_id: str
    chat_type: str
    message_type: str
    text: str
    mentions: list[dict[str, Any]]


@dataclass
class PendingSelection:
    query: str
    candidates: list[DiscoveryCandidate]
    no_translate: bool
    history: list[str] = field(default_factory=list)
    revision: int = 0


_seen_lock = threading.Lock()
_seen_message_ids: set[str] = set()
_pending_lock = threading.Lock()
_pending_selections: dict[str, PendingSelection] = {}
_conversation_revisions: dict[str, int] = {}


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "enabled"}


def _event_to_dict(data: Any, lark_module: Any) -> dict[str, Any]:
    if isinstance(data, dict):
        return data
    marshalled = lark_module.JSON.marshal(data)
    if isinstance(marshalled, str):
        return json.loads(marshalled)
    if isinstance(marshalled, dict):
        return marshalled
    return json.loads(str(marshalled))


def _message_from_event(event_payload: dict[str, Any]) -> IncomingMessage | None:
    event = event_payload.get("event") or {}
    message = event.get("message") or {}
    sender = event.get("sender") or {}
    sender_obj = sender.get("sender_id") or {}
    sender_id = str(sender_obj.get("open_id") or sender_obj.get("user_id") or sender_obj.get("union_id") or "")
    chat_id = str(message.get("chat_id") or "")
    message_id = str(message.get("message_id") or "")
    message_type = str(message.get("message_type") or "")
    chat_type = str(message.get("chat_type") or "")
    mentions = message.get("mentions") or []

    if not message_id:
        return None

    text = ""
    if message_type == "text":
        content = message.get("content") or "{}"
        if isinstance(content, str):
            try:
                content_obj = json.loads(content)
            except json.JSONDecodeError:
                content_obj = {"text": content}
        else:
            content_obj = content
        text = collapse_whitespace(str(content_obj.get("text") or ""))

    return IncomingMessage(
        message_id=message_id,
        chat_id=chat_id,
        sender_id=sender_id,
        chat_type=chat_type,
        message_type=message_type,
        text=text,
        mentions=mentions,
    )


def _strip_mentions(text: str, mentions: list[dict[str, Any]]) -> str:
    cleaned = text
    for mention in mentions:
        key = str(mention.get("key") or "")
        name = str(mention.get("name") or "")
        if key:
            cleaned = cleaned.replace(key, " ")
            cleaned = cleaned.replace(f"@{key}", " ")
        if name:
            cleaned = cleaned.replace(f"@{name}", " ")
            cleaned = cleaned.replace(name, " ")
    cleaned = AT_TAG_RE.sub(" ", cleaned)
    cleaned = AT_TOKEN_RE.sub(" ", cleaned)
    return collapse_whitespace(cleaned)


def _has_inline_at_marker(text: str) -> bool:
    return bool(AT_TAG_RE.search(text) or AT_TOKEN_RE.search(text))


def _group_requires_mention() -> bool:
    return _env_bool("FEISHU_BOT_GROUP_REQUIRE_MENTION", True)


def _group_message_mentions_bot(message: IncomingMessage) -> bool:
    # Feishu normally fills message.mentions for @bot messages. Some tenants or
    # SDK payload variants only leave an inline <at> or @_user_ marker in text.
    return bool(message.mentions or _has_inline_at_marker(message.text))


def _is_duplicate(message_id: str) -> bool:
    with _seen_lock:
        if message_id in _seen_message_ids:
            return True
        _seen_message_ids.add(message_id)
        if len(_seen_message_ids) > 1000:
            for old_id in list(_seen_message_ids)[:200]:
                _seen_message_ids.discard(old_id)
        return False


def _parse_request(message: IncomingMessage, *, allow_unmentioned_group_reply: bool = False) -> tuple[str, bool] | None:
    if message.message_type != "text":
        print(f"[feishu-bot] ignored non-text message type={message.message_type}", flush=True)
        return None

    if message.chat_type == "group" and _group_requires_mention() and not allow_unmentioned_group_reply:
        if not _group_message_mentions_bot(message):
            print(
                "[feishu-bot] ignored group message without @ mention "
                f"chat_id={message.chat_id} text={message.text!r}",
                flush=True,
            )
            return None

    text = _strip_mentions(message.text, message.mentions)
    if not text:
        print(
            f"[feishu-bot] ignored empty text after mention stripping "
            f"chat_type={message.chat_type} mentions={len(message.mentions)}",
            flush=True,
        )
        return None

    lowered = text.lower()
    if lowered in {"help", "/help", "帮助", "说明"}:
        return ("", True)

    no_translate = False
    for prefix in ("--no-translate", "不翻译"):
        if text.startswith(prefix):
            no_translate = True
            text = collapse_whitespace(text.removeprefix(prefix))
            break

    if not text:
        return ("", True)
    return (text, no_translate)


def _conversation_key(message: IncomingMessage) -> str:
    if message.chat_type == "p2p":
        return f"p2p:{message.sender_id or message.chat_id}"
    return f"group:{message.chat_id}:{message.sender_id}"


def _parse_confirmation(text: str) -> int | None:
    match = re.fullmatch(r"(?:确认|选|选择|choose|confirm)\s*([1-5])", text.strip(), flags=re.IGNORECASE)
    if match:
        return int(match.group(1))
    return None


def _is_cancel(text: str) -> bool:
    return text.strip().lower() in {"取消", "cancel", "退出", "算了"}


def _next_revision(conversation_key: str) -> int:
    with _pending_lock:
        revision = _conversation_revisions.get(conversation_key, 0) + 1
        _conversation_revisions[conversation_key] = revision
        return revision


def _clear_pending(conversation_key: str, *, bump_revision: bool = True) -> None:
    with _pending_lock:
        _pending_selections.pop(conversation_key, None)
        if bump_revision:
            _conversation_revisions[conversation_key] = _conversation_revisions.get(conversation_key, 0) + 1


def _pending_for_confirmation(
    conversation_key: str,
    selected_index: int,
) -> tuple[DiscoveryCandidate | None, bool]:
    with _pending_lock:
        pending = _pending_selections.get(conversation_key)
        if pending and 1 <= selected_index <= len(pending.candidates):
            selected = pending.candidates[selected_index - 1]
            no_translate = pending.no_translate
            _pending_selections.pop(conversation_key, None)
            _conversation_revisions[conversation_key] = _conversation_revisions.get(conversation_key, 0) + 1
            return selected, no_translate
    return None, False


def _candidate_query_summary(pending: PendingSelection) -> str:
    if not pending.candidates:
        return ""
    lines = [f"上一轮线索：{pending.query}", "上一轮候选："]
    for index, candidate in enumerate(pending.candidates[:5], 1):
        paper = candidate.paper
        lines.append(f"{index}. {paper.title} ({paper.arxiv_id}, {paper.published})")
    return "\n".join(lines)


def _looks_like_refinement(text: str) -> bool:
    lowered = text.strip().lower()
    if lowered in {"换一批", "再找", "重新找", "重搜", "重新检索", "more", "next", "retry"}:
        return True
    prefixes = (
        "更偏",
        "偏",
        "加上",
        "加",
        "排除",
        "不要",
        "不是",
        "找",
        "限定",
        "只看",
        "最近",
        "更新",
        "换成",
        "换一个",
        "换篇",
    )
    return lowered.startswith(prefixes)


def _query_from_followup(text: str, pending: PendingSelection | None) -> tuple[str, bool, list[str]]:
    cleaned = collapse_whitespace(text)
    if not pending:
        return cleaned, False, []

    lowered = cleaned.lower()
    if lowered in {"换一批", "再找", "重新找", "重搜", "重新检索", "more", "next", "retry"}:
        excluded = [candidate.paper.arxiv_id for candidate in pending.candidates[:5]]
        return pending.query, True, excluded

    if _looks_like_refinement(cleaned):
        query = f"{pending.query} {cleaned}"
        return collapse_whitespace(query), True, []

    return cleaned, False, []


def _format_candidates(candidates: list[DiscoveryCandidate]) -> str:
    lines = [
        "我找到了这些候选论文，请回复“确认 1”这样的格式选择：",
        "",
    ]
    for index, candidate in enumerate(candidates, 1):
        paper = candidate.paper
        authors = ", ".join(paper.authors[:3])
        if len(paper.authors) > 3:
            authors += " 等"
        published = f"，{paper.published}" if paper.published else ""
        lines.append(f"{index}. [{paper.arxiv_id}] {paper.title}")
        score_text = f"，检索分：{candidate.score:.1f}" if candidate.score else ""
        confidence_text = f"，置信度：{candidate.confidence}" if candidate.confidence else ""
        lines.append(f"   作者：{authors or '未知'}{published}{score_text}{confidence_text}")
        if candidate.reason:
            lines.append(f"   理由：{candidate.reason}")
    lines.append("")
    lines.append("也可以直接发送新的论文标题、arXiv ID 或补充线索重新检索，例如“更偏 VLA”“加上 2025”“换一批”。")
    lines.append("回复“取消”可放弃本次选择。")
    return "\n".join(lines)


def _format_result(result: PaperJobResult) -> str:
    paper = result.paper
    return (
        "论文已生成\n\n"
        f"标题：{paper['title']}\n"
        f"arXiv ID：{paper['arxiv_id']}\n\n"
        f"手机阅读链接：\n{result.read_url}\n\n"
        f"arXiv 原文：\n{paper.get('abs_url', '')}\n\n"
        f"PDF：\n{paper.get('pdf_url', '')}\n\n"
        f"摘要速读：\n{result.brief_summary}"
    )


def _format_initial_result(result: InitialPaperJobResult) -> str:
    paper = result.paper
    return (
        "阅读页已生成，翻译正在后台进行\n\n"
        f"标题：{paper['title']}\n"
        f"arXiv ID：{paper['arxiv_id']}\n\n"
        f"手机阅读链接：\n{result.read_url}\n\n"
        "当前链接已可阅读英文原文。翻译完成后我会再通知你，刷新同一链接即可查看中文版。"
    )


def _format_translation_complete(result: PaperJobResult) -> str:
    paper = result.paper
    return (
        "翻译已完成\n\n"
        f"标题：{paper['title']}\n"
        f"arXiv ID：{paper['arxiv_id']}\n\n"
        "刷新刚才的阅读链接即可查看中文版。\n\n"
        f"摘要速读：\n{result.brief_summary}"
    )


def _acknowledge_message(feishu: FeishuAppClient, message_id: str) -> None:
    try:
        feishu.add_reaction(message_id, os.getenv("FEISHU_BOT_ACK_EMOJI", "OK"))
    except Exception as exc:
        print(f"[feishu-bot] failed to add reaction: {type(exc).__name__}: {exc}", flush=True)


def _run_job(
    message_id: str,
    query: str | None,
    no_translate: bool,
    feishu: FeishuAppClient,
    arxiv_id: str | None = None,
) -> None:
    try:
        deploy = _env_bool("FEISHU_BOT_DEPLOY", True)
        should_translate = not no_translate and _env_bool("FEISHU_BOT_TRANSLATE", True)
        progress = lambda message: print(f"[paper-job] {message}", flush=True)

        if not should_translate:
            result = generate_paper_reader(
                query=query,
                arxiv_id=arxiv_id,
                translate=False,
                deploy=deploy,
                progress=progress,
            )
            feishu.reply_text(message_id, _format_result(result))
            return

        initial = generate_initial_reader(
            query=query,
            arxiv_id=arxiv_id,
            deploy=deploy,
            progress=progress,
        )
        feishu.reply_text(message_id, _format_initial_result(initial))

        translated = complete_translation_for_reader(
            initial,
            deploy=deploy,
            update_every=int(os.getenv("FEISHU_BOT_UPDATE_EVERY", "4")),
            progress=progress,
        )
        feishu.reply_text(message_id, _format_translation_complete(translated))
    except UserFacingError as exc:
        feishu.reply_text(message_id, f"处理失败：{exc}")
    except Exception as exc:
        feishu.reply_text(message_id, f"处理失败：{type(exc).__name__}: {exc}")


def _run_discovery(
    message_id: str,
    conversation_key: str,
    query: str,
    no_translate: bool,
    feishu: FeishuAppClient,
    revision: int,
    history: list[str] | None = None,
    excluded_ids: list[str] | None = None,
) -> None:
    try:
        print(f"[paper-discovery] start query={query!r}", flush=True)
        context = "\n".join(history[-2:]) if history else None
        discovery = discover_papers(query, max_results=5, context=context, excluded_ids=excluded_ids)
        candidates = discovery.candidates
        print(
            f"[paper-discovery] done query={query!r} candidates={len(candidates)} "
            f"used_llm={discovery.used_llm}",
            flush=True,
        )
        with _pending_lock:
            if _conversation_revisions.get(conversation_key) != revision:
                print(f"[paper-discovery] stale result ignored query={query!r}", flush=True)
                return
        if not candidates:
            feishu.reply_text(message_id, "没有找到可靠 arXiv 候选。")
            return

        with _pending_lock:
            _pending_selections[conversation_key] = PendingSelection(
                query=query,
                candidates=candidates,
                no_translate=no_translate,
                history=list(history or []),
                revision=revision,
            )
        source_text = "DeepSeek + arXiv" if discovery.used_llm else "arXiv"
        feishu.reply_text(message_id, f"检索来源：{source_text}\n\n" + _format_candidates(candidates))
    except UserFacingError as exc:
        feishu.reply_text(message_id, f"搜索失败：{exc}")
    except Exception as exc:
        print(f"[paper-discovery] failed query={query!r}: {type(exc).__name__}: {exc}", flush=True)
        feishu.reply_text(message_id, f"搜索失败：{type(exc).__name__}: {exc}")


def main() -> int:
    load_dotenv()

    try:
        import lark_oapi as lark
    except ImportError as exc:
        raise UserFacingError("缺少 lark-oapi。请先执行：pip install -r requirements.txt") from exc

    app_id = os.getenv("FEISHU_APP_ID", "")
    app_secret = os.getenv("FEISHU_APP_SECRET", "")
    if not app_id or not app_secret:
        raise UserFacingError("缺少 FEISHU_APP_ID 或 FEISHU_APP_SECRET。请在 .env 中填写飞书自建应用凭据。")

    feishu = FeishuAppClient(app_id=app_id, app_secret=app_secret)
    executor = ThreadPoolExecutor(max_workers=int(os.getenv("FEISHU_BOT_WORKERS", "1")))

    def handle_message(data: Any) -> None:
        try:
            payload = _event_to_dict(data, lark)
            message = _message_from_event(payload)
            if not message or _is_duplicate(message.message_id):
                return
            print(
                f"[feishu-bot] received message id={message.message_id} "
                f"chat_type={message.chat_type} type={message.message_type} "
                f"mentions={len(message.mentions)} text={message.text!r}",
                flush=True,
            )

            conversation_key = _conversation_key(message)
            with _pending_lock:
                pending_selection = _pending_selections.get(conversation_key)
                has_pending_selection = pending_selection is not None

            parsed = _parse_request(
                message,
                allow_unmentioned_group_reply=has_pending_selection,
            )
            if parsed is None:
                return

            query, no_translate = parsed
            if not query:
                feishu.reply_text(message.message_id, HELP_TEXT)
                return

            _acknowledge_message(feishu, message.message_id)

            cleaned_query = collapse_whitespace(query)

            if _is_cancel(cleaned_query):
                _clear_pending(conversation_key)
                feishu.reply_text(message.message_id, "已取消本次论文选择。")
                return

            selected_index = _parse_confirmation(cleaned_query)
            if selected_index is not None:
                selected, selected_no_translate = _pending_for_confirmation(conversation_key, selected_index)

                if selected is None:
                    feishu.reply_text(message.message_id, "没有可确认的候选论文。请先发送论文标题，我会列出候选结果。")
                    return
                selected_paper = selected.paper

                feishu.reply_text(
                    message.message_id,
                    f"已确认：{selected_paper.title}\n正在生成论文阅读页。",
                )
                executor.submit(
                    _run_job,
                    message.message_id,
                    None,
                    selected_no_translate,
                    feishu,
                    selected_paper.arxiv_id,
                )
                return

            if is_arxiv_id(cleaned_query):
                if pending_selection:
                    _clear_pending(conversation_key)
                feishu.reply_text(message.message_id, "已收到，正在生成论文阅读页。")
                executor.submit(_run_job, message.message_id, cleaned_query, no_translate, feishu)
                return

            history: list[str] = []
            discovery_query = cleaned_query
            excluded_ids: list[str] = []
            if pending_selection:
                discovery_query, is_refinement, excluded_ids = _query_from_followup(cleaned_query, pending_selection)
                history = [*pending_selection.history, _candidate_query_summary(pending_selection)]
                _clear_pending(conversation_key, bump_revision=False)
                if is_refinement:
                    feishu.reply_text(message.message_id, "已收到补充线索，正在基于上一轮结果继续检索。")
                else:
                    feishu.reply_text(message.message_id, "已收到新的线索，正在重新检索候选论文。")

            revision = _next_revision(conversation_key)

            executor.submit(
                _run_discovery,
                message.message_id,
                conversation_key,
                discovery_query,
                no_translate,
                feishu,
                revision,
                history,
                excluded_ids,
            )
        except Exception as exc:
            print(f"[feishu-bot] message handler failed: {type(exc).__name__}: {exc}", flush=True)

    event_handler = (
        lark.EventDispatcherHandler.builder(
            os.getenv("FEISHU_ENCRYPT_KEY", ""),
            os.getenv("FEISHU_VERIFICATION_TOKEN", ""),
        )
        .register_p2_im_message_receive_v1(handle_message)
        .build()
    )

    ws_client = lark.ws.Client(
        app_id,
        app_secret,
        event_handler=event_handler,
        log_level=lark.LogLevel.INFO,
    )
    print("飞书机器人已启动，正在等待消息。", flush=True)
    ws_client.start()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except UserFacingError as exc:
        print(f"错误：{exc}")
        raise SystemExit(2)
