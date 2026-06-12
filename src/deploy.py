from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from .utils import PROJECT_ROOT, UserFacingError, slug_for_file


def public_url_for(arxiv_id: str, local_path: Path) -> str:
    base_url = os.getenv("PUBLIC_BASE_URL")
    if base_url:
        return f"{base_url.rstrip('/')}/papers/{slug_for_file(arxiv_id)}.html"
    return local_path.resolve().as_uri()


def deploy_output() -> None:
    project_name = os.getenv("CLOUDFLARE_PAGES_PROJECT", "paper-reader")
    token = os.getenv("CLOUDFLARE_API_TOKEN")
    account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID")
    if not token or not account_id:
        raise UserFacingError(
            "缺少 CLOUDFLARE_API_TOKEN 或 CLOUDFLARE_ACCOUNT_ID。"
            "可设置环境变量，或使用 --no-deploy 只生成本地 HTML。"
        )

    cmd = [
        "npx",
        "--yes",
        "wrangler",
        "pages",
        "deploy",
        "output",
        "--project-name",
        project_name,
        "--commit-dirty=true",
    ]
    env = {
        **os.environ,
        "CI": "true",
        "NO_COLOR": "1",
        "WRANGLER_SEND_METRICS": "false",
    }
    attempts = max(1, int(os.getenv("CLOUDFLARE_DEPLOY_RETRIES", "3")))
    retry_delay = max(0.0, float(os.getenv("CLOUDFLARE_DEPLOY_RETRY_DELAY", "3")))
    last_error: Exception | None = None
    try:
        for attempt in range(1, attempts + 1):
            try:
                subprocess.run(
                    cmd,
                    cwd=PROJECT_ROOT,
                    check=True,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    timeout=int(os.getenv("CLOUDFLARE_DEPLOY_TIMEOUT", "180")),
                )
                return
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
                last_error = exc
                if attempt >= attempts:
                    break
                print(
                    f"[deploy] Cloudflare Pages deploy failed on attempt {attempt}/{attempts}; retrying in {retry_delay:g}s: {exc}",
                    flush=True,
                )
                if retry_delay:
                    time.sleep(retry_delay)
    except FileNotFoundError as exc:
        raise UserFacingError("没有找到 npx。请安装 Node.js/Wrangler，或使用 --no-deploy。") from exc

    if isinstance(last_error, subprocess.TimeoutExpired):
        raise UserFacingError("Cloudflare Pages 部署超时，请检查 wrangler 登录/权限或网络状态。") from last_error
    if isinstance(last_error, subprocess.CalledProcessError):
        raise UserFacingError(f"Cloudflare Pages 部署失败，退出码：{last_error.returncode}") from last_error
