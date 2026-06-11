from __future__ import annotations

import os

import requests

from .utils import UserFacingError


def send_feishu_message(webhook_url: str, text: str) -> dict:
    payload = {"msg_type": "text", "content": {"text": text}}
    response = requests.post(webhook_url, json=payload, timeout=10)
    response.raise_for_status()
    result = response.json()
    if result.get("code") not in (None, 0):
        raise UserFacingError(f"飞书机器人返回错误：{result}")
    return result


def notify_paper(paper: dict, read_url: str, brief_summary: str) -> dict:
    webhook_url = os.getenv("FEISHU_WEBHOOK_URL")
    if not webhook_url:
        raise UserFacingError("缺少 FEISHU_WEBHOOK_URL。可设置环境变量，或使用 --no-feishu。")

    text = (
        "📄 论文已生成\n\n"
        f"标题：{paper['title']}\n"
        f"arXiv ID：{paper['arxiv_id']}\n\n"
        "手机阅读链接：\n"
        f"{read_url}\n\n"
        "arXiv 原文：\n"
        f"{paper.get('abs_url', '')}\n\n"
        "PDF：\n"
        f"{paper.get('pdf_url', '')}\n\n"
        "摘要速读：\n"
        f"{brief_summary}"
    )
    return send_feishu_message(webhook_url, text)
