from __future__ import annotations

import json
import os
import time
from urllib.parse import quote

import requests

from .utils import UserFacingError


class FeishuAppClient:
    def __init__(
        self,
        app_id: str | None = None,
        app_secret: str | None = None,
        base_url: str | None = None,
    ) -> None:
        self.app_id = app_id or os.getenv("FEISHU_APP_ID", "")
        self.app_secret = app_secret or os.getenv("FEISHU_APP_SECRET", "")
        self.base_url = (base_url or os.getenv("FEISHU_OPEN_BASE_URL") or "https://open.feishu.cn").rstrip("/")
        self._tenant_access_token = ""
        self._token_expires_at = 0.0

        if not self.app_id or not self.app_secret:
            raise UserFacingError("缺少 FEISHU_APP_ID 或 FEISHU_APP_SECRET。请在 .env 中填写飞书自建应用凭据。")

    def _tenant_token(self) -> str:
        now = time.time()
        if self._tenant_access_token and now < self._token_expires_at - 60:
            return self._tenant_access_token

        response = requests.post(
            f"{self.base_url}/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": self.app_id, "app_secret": self.app_secret},
            timeout=10,
        )
        response.raise_for_status()
        result = response.json()
        if result.get("code") != 0:
            raise UserFacingError(f"获取飞书 tenant_access_token 失败：{result}")

        token = result.get("tenant_access_token")
        if not token:
            raise UserFacingError(f"飞书 token 响应缺少 tenant_access_token：{result}")

        self._tenant_access_token = token
        self._token_expires_at = now + int(result.get("expire") or 7200)
        return token

    def reply_text(self, message_id: str, text: str) -> dict:
        token = self._tenant_token()
        payload = {
            "msg_type": "text",
            "content": json.dumps({"text": text}, ensure_ascii=False),
        }
        response = requests.post(
            f"{self.base_url}/open-apis/im/v1/messages/{quote(message_id)}/reply",
            headers={"Authorization": f"Bearer {token}"},
            json=payload,
            timeout=15,
        )
        response.raise_for_status()
        result = response.json()
        if result.get("code") != 0:
            raise UserFacingError(f"飞书消息回复失败：{result}")
        return result

    def add_reaction(self, message_id: str, emoji_type: str = "OK") -> dict:
        token = self._tenant_token()
        payload = {
            "reaction_type": {
                "emoji_type": emoji_type,
            }
        }
        response = requests.post(
            f"{self.base_url}/open-apis/im/v1/messages/{quote(message_id)}/reactions",
            headers={"Authorization": f"Bearer {token}"},
            json=payload,
            timeout=5,
        )
        response.raise_for_status()
        result = response.json()
        if result.get("code") != 0:
            raise UserFacingError(f"飞书消息表情回复失败：{result}")
        return result
