from __future__ import annotations

import argparse
import sys

from dotenv import load_dotenv

from src.arxiv_search import resolve_paper
from src.deploy import deploy_output, public_url_for
from src.feishu_notify import notify_paper
from src.html_cleaner import clean_html
from src.html_fetcher import fetch_html
from src.page_builder import build_page
from src.translator import build_fallback_pairs, summarize_pairs, translate_chunks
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
        paper_info = resolve_paper(args.query, args.arxiv_id)
        paper = paper_info.as_dict()
        print(f"已找到论文：{paper['title']} ({paper['arxiv_id']})")

        fetched = fetch_html(paper["arxiv_id"])
        print(f"已获取 HTML：{fetched.source_name} -> {fetched.raw_path}")

        cleaned = clean_html(fetched.html, fetched.source_url, mode=args.mode)
        if args.no_translate:
            pairs = build_fallback_pairs(cleaned.chunks)
        else:
            pairs = translate_chunks(cleaned.chunks)

        brief_summary = summarize_pairs(pairs, paper["title"], paper["summary"])
        output_path = build_page(paper, cleaned, pairs, brief_summary, fetched.source_url)

        if args.no_deploy:
            read_url = public_url_for(paper["arxiv_id"], output_path)
        else:
            deploy_output()
            read_url = public_url_for(paper["arxiv_id"], output_path)

        feishu_sent = False
        if not args.no_feishu:
            notify_paper(paper, read_url, brief_summary)
            feishu_sent = True

        print()
        print("论文已生成：")
        print(f"标题：{paper['title']}")
        print(f"arXiv ID：{paper['arxiv_id']}")
        print(f"阅读链接：{read_url}")
        print(f"本地文件：{output_path}")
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
