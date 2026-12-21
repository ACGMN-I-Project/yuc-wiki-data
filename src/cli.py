"""Command line interface: ``yuc-wiki [options]``."""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from build import assemble_sources, build_outputs
from fetch import DEFAULT_BASE_URL, Fetcher, FetchError, fetch_all


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yuc-wiki",
        description="Fetch yuc.wiki pages, normalize them and write Schema v4 JSON backups.",
    )
    parser.add_argument(
        "--output",
        default="data",
        help="output directory for the generated JSON files (default: %(default)s)",
    )
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help="site base URL to fetch from (default: %(default)s)",
    )
    parser.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout in seconds")
    parser.add_argument("--retries", type=int, default=5, help="HTTP attempts per page")
    parser.add_argument(
        "--delay", type=float, default=0.5, help="delay between HTTP requests in seconds"
    )
    parser.add_argument("--quiet", action="store_true", help="only print the final summary")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    fetcher = Fetcher(
        base_url=args.base_url,
        timeout=args.timeout,
        retries=args.retries,
        delay=args.delay,
    )
    started = time.monotonic()
    try:
        pages = fetch_all(fetcher)
        sources = assemble_sources(pages)
        changed = build_outputs(
            sources, Path(args.output), now=datetime.now(timezone.utc)
        )
    except (FetchError, ValueError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    total = sum(len(s.items) for s in sources)
    season_count = sum(1 for s in sources if s.doc_type == "season")
    elapsed = time.monotonic() - started
    if not args.quiet:
        print("=== 数据统计 ===")
        for source in sources:
            print(
                f"{source.key}：{len(source.items)} 条"
                f"（来源更新时间：{source.source_updated_at or '无'}）"
            )
        for path in changed:
            print(f"已更新：{path}")
    print(
        f"完成：{season_count} 个季度，{len(sources)} 个来源，"
        f"共 {total} 条，更新 {len(changed)} 个文件，耗时 {elapsed:.1f} 秒"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
