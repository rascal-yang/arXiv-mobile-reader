from __future__ import annotations

import os
import subprocess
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
        "wrangler",
        "pages",
        "deploy",
        "output",
        "--project-name",
        project_name,
    ]
    try:
        subprocess.run(cmd, cwd=PROJECT_ROOT, check=True)
    except FileNotFoundError as exc:
        raise UserFacingError("没有找到 npx。请安装 Node.js/Wrangler，或使用 --no-deploy。") from exc
    except subprocess.CalledProcessError as exc:
        raise UserFacingError(f"Cloudflare Pages 部署失败，退出码：{exc.returncode}") from exc
