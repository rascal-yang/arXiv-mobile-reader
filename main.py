from __future__ import annotations

import argparse
import sys

from dotenv import load_dotenv

from src.feishu_notify import notify_paper
from src.paper_job import generate_paper_reader
from src.utils import UserFacingError, ensure_dirs


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="生成适合手机阅读的 arXiv 论文 HTML，并可部署到 Cloudflare Pages 后推送飞书。"
    )
    parser.add_argument("query", nargs="?", help="论文标题或 arXiv ID")
    parser.add_argument("--id", dest="arxiv_id", help="arXiv ID，例如 2401.12345")
    parser.add_argument(
        "--mode",
        choices=["summary", "full"],
        default="full",
        help="兼容参数；当前默认保留完整正文到 Conclusion",
    )
    parser.add_argument("--no-translate", action="store_true", help="不调用 LLM，只生成英文阅读页")
    parser.add_argument("--no-deploy", action="store_true", help="只生成本地 HTML，不部署 Cloudflare Pages")
    parser.add_argument("--no-feishu", action="store_true", help="不推送飞书机器人")
    return parser.parse_args()


def main() -> int:
    load_dotenv()
    ensure_dirs()
    args = parse_args()

    try:
        result = generate_paper_reader(
            args.query,
            args.arxiv_id,
            mode=args.mode,
            translate=not args.no_translate,
            deploy=not args.no_deploy,
            progress=print,
        )

        feishu_sent = False
        if not args.no_feishu:
            notify_paper(result.paper, result.read_url, result.brief_summary)
            feishu_sent = True

        print()
        print("论文已生成：")
        print(f"标题：{result.paper['title']}")
        print(f"arXiv ID：{result.paper['arxiv_id']}")
        print(f"阅读链接：{result.read_url}")
        print(f"本地文件：{result.output_path}")
        if feishu_sent:
            print()
            print("已推送到飞书。")
        elif args.no_feishu:
            print()
            print("已跳过飞书推送。")
        return 0
    except UserFacingError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已取消。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
