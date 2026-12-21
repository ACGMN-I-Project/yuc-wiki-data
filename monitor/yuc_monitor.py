#!/usr/bin/env python3
"""RSS monitor for yuc.wiki that triggers the GitHub Actions backup workflow.

Polls the site's Atom feed (``http://yuc.wiki/atom.xml``); when the feed or
any entry changes it calls the GitHub API to dispatch
``.github/workflows/backup.yml`` on the yuc-wiki-data repository.

Standard library only (no pip dependencies) so it runs on a Raspberry Pi or
any 24/7 host.

First run records a baseline without triggering anything; subsequent runs
trigger only when the feed actually changes.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ATOM = "{http://www.w3.org/2005/Atom}"
LOG = logging.getLogger("yuc-wiki-monitor")


UTC8 = timezone(timedelta(hours=8))


def now_utc8() -> str:
    return datetime.now(UTC8).isoformat(timespec="seconds")


class UTC8Formatter(logging.Formatter):
    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, UTC8)
        return dt.strftime(datefmt or "%Y-%m-%d %H:%M:%S%z")


def load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        LOG.warning("cannot read state file %s: %s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def normalize_href(href: str) -> str:
    """Match the backup parser's canonical Atom link key."""
    value = href.strip()
    if value.startswith("http://"):
        value = "https://" + value[len("http://"):]
    return value.rstrip("/")


def _retry_delay(attempt: int, retry_after: str | None = None) -> float:
    if retry_after:
        try:
            seconds = float(retry_after.strip())
            return max(0.0, min(seconds, 60.0))
        except ValueError:
            try:
                dt = parsedate_to_datetime(retry_after)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                seconds = (dt - datetime.now(timezone.utc)).total_seconds()
                return max(0.0, min(seconds, 60.0))
            except (TypeError, ValueError, OverflowError):
                pass
    return float(min(2 ** (attempt - 1), 8))


def fetch_feed(
    url: str,
    *,
    etag: str | None = None,
    last_modified: str | None = None,
    timeout: float = 30.0,
    attempts: int = 3,
) -> tuple[int, bytes, str | None, str | None]:
    """GET the feed; returns ``(status, body, etag, last_modified)``.

    Network errors and HTTP 429/5xx responses are retried with backoff,
    honoring Retry-After when present.
    """
    headers = {
        "User-Agent": "yuc-wiki-monitor/0.1",
        "Accept": "application/atom+xml, application/xml;q=0.9, text/xml;q=0.9, */*;q=0.1",
        "Connection": "close",
    }
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    last_error: Exception | None = None
    max_attempts = max(1, attempts)
    for attempt in range(1, max_attempts + 1):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return (
                    resp.status,
                    resp.read(),
                    resp.headers.get("ETag"),
                    resp.headers.get("Last-Modified"),
                )
        except urllib.error.HTTPError as exc:
            if exc.code == 304:
                return 304, b"", etag, last_modified
            retryable = exc.code == 429 or 500 <= exc.code < 600
            if not retryable or attempt >= max_attempts:
                raise
            last_error = exc
            retry_after = exc.headers.get("Retry-After") if exc.headers is not None else None
            delay = _retry_delay(attempt, retry_after)
            LOG.warning(
                "GET %s returned HTTP %s; retrying in %.1fs", url, exc.code, delay
            )
            time.sleep(delay)
        except (urllib.error.URLError, OSError) as exc:
            last_error = exc
            if attempt >= max_attempts:
                break
            delay = _retry_delay(attempt)
            LOG.warning("GET %s failed (%s); retrying in %.1fs", url, exc, delay)
            time.sleep(delay)
    raise RuntimeError(f"GET {url} failed after {max_attempts} attempts: {last_error}")


def parse_feed(body: bytes) -> tuple[str, dict[str, str]]:
    root = ET.fromstring(body)
    feed_updated = (root.findtext(ATOM + "updated") or "").strip()
    entries: dict[str, str] = {}
    for node in root.findall(ATOM + "entry"):
        link = node.find(ATOM + "link")
        href = (link.get("href") or "").strip() if link is not None else ""
        updated = (node.findtext(ATOM + "updated") or "").strip()
        if href:
            entries[normalize_href(href)] = updated
    return feed_updated, entries


def detect_changes(
    state: dict, feed_updated: str, entries: dict[str, str]
) -> list[str] | None:
    """Return a list of change descriptions, or ``None`` if no baseline."""
    old_raw = state.get("entries")
    if old_raw is None:
        return None
    if not isinstance(old_raw, dict):
        return None
    old_entries = {normalize_href(str(href)): updated for href, updated in old_raw.items()}
    changes: list[str] = []
    for href, updated in entries.items():
        if href not in old_entries:
            changes.append(f"new entry: {href}")
        elif old_entries[href] != updated:
            changes.append(f"updated: {href} ({old_entries[href]} -> {updated})")
    for href in old_entries:
        if href not in entries:
            changes.append(f"removed: {href}")
    if not changes and state.get("feed_updated") != feed_updated:
        changes.append(f"feed updated: {state.get('feed_updated')} -> {feed_updated}")
    return changes


def trigger_workflow(
    *,
    repo: str,
    workflow: str,
    ref: str,
    token: str,
    timeout: float = 30.0,
    attempts: int = 3,
) -> int:
    """Call the workflow_dispatch endpoint (needs a PAT with Actions: write)."""
    url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches"
    payload = json.dumps({"ref": ref}).encode("utf-8")
    max_attempts = max(1, attempts)
    last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        req = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "User-Agent": "yuc-wiki-monitor/0.1",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status not in (200, 201, 204):
                    raise RuntimeError(f"unexpected GitHub API status {resp.status}")
                return resp.status
        except urllib.error.HTTPError as exc:
            retryable = exc.code == 429 or 500 <= exc.code < 600
            if not retryable:
                detail = ""
                try:
                    body = exc.read().decode("utf-8", "replace").strip()
                    if body:
                        detail = f": {body[:300]}"
                except Exception:
                    pass
                raise RuntimeError(
                    f"GitHub API rejected dispatch with HTTP {exc.code}{detail}"
                ) from exc
            last_error = exc
            if attempt >= max_attempts:
                break
            retry_after = exc.headers.get("Retry-After") if exc.headers is not None else None
            delay = _retry_delay(attempt, retry_after)
            LOG.warning(
                "workflow dispatch returned HTTP %s; retrying in %.1fs", exc.code, delay
            )
            time.sleep(delay)
        except (urllib.error.URLError, OSError) as exc:
            last_error = exc
            if attempt >= max_attempts:
                break
            delay = _retry_delay(attempt)
            LOG.warning("workflow dispatch failed (%s); retrying in %.1fs", exc, delay)
            time.sleep(delay)
    raise RuntimeError(
        f"workflow dispatch to {repo}/{workflow} failed after "
        f"{max_attempts} attempts: {last_error}"
    )


def run_once(args: argparse.Namespace) -> str:
    """Perform one check; returns a short status string."""
    state_path = Path(os.path.expanduser(args.state))
    state = load_state(state_path)
    etag = None if args.force else state.get("etag")
    last_modified = None if args.force else state.get("last_modified")

    status, body, new_etag, new_last_modified = fetch_feed(
        args.feed, etag=etag, last_modified=last_modified, timeout=args.timeout
    )
    if status == 304:
        LOG.info("feed not modified (304)")
        return "not-modified"

    feed_updated, entries = parse_feed(body)
    changes = detect_changes(state, feed_updated, entries)
    if changes is None:
        if not args.dry_run:
            save_state(
                state_path,
                {
                    "etag": new_etag,
                    "last_modified": new_last_modified,
                    "feed_updated": feed_updated,
                    "entries": entries,
                    "baseline_at": now_utc8(),
                },
            )
        LOG.info("baseline recorded: %d feed entries (no trigger)", len(entries))
        return "baseline"

    if not changes:
        if not args.dry_run:
            state["etag"] = new_etag
            state["last_modified"] = new_last_modified
            save_state(state_path, state)
        LOG.info("feed unchanged")
        return "unchanged"

    for change in changes:
        LOG.info("change detected: %s", change)

    if args.dry_run:
        LOG.info("dry-run: not triggering %s", args.workflow)
        return "changed-dry-run"
    if not args.token:
        LOG.error("change detected but GITHUB_TOKEN is not set; not triggering")
        return "error"

    status_code = trigger_workflow(
        repo=args.repo,
        workflow=args.workflow,
        ref=args.ref,
        token=args.token,
        timeout=args.timeout,
    )
    save_state(
        state_path,
        {
            "etag": new_etag,
            "last_modified": new_last_modified,
            "feed_updated": feed_updated,
            "entries": entries,
            "last_triggered_at": now_utc8(),
            "last_trigger_status": status_code,
        },
    )
    LOG.info("triggered workflow %s on %s (HTTP %s)", args.workflow, args.repo, status_code)
    return "triggered"


def _env(name: str, default: str) -> str:
    return os.environ.get(name) or default


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yuc_monitor.py",
        description="Watch yuc.wiki's Atom feed and dispatch the GitHub backup workflow on change.",
    )
    parser.add_argument(
        "--feed",
        default=_env("YUC_FEED", "https://yuc.wiki/atom.xml"),
        help="Atom feed URL (default: $YUC_FEED or %(default)s)",
    )
    parser.add_argument(
        "--repo",
        default=_env("YUC_REPO", "ACGMN-I-Project/yuc-wiki-data"),
        help="owner/name of the GitHub repo (default: $YUC_REPO or %(default)s)",
    )
    parser.add_argument(
        "--workflow",
        default=_env("YUC_WORKFLOW", "backup.yml"),
        help="workflow file name to dispatch (default: $YUC_WORKFLOW or %(default)s)",
    )
    parser.add_argument(
        "--ref",
        default=_env("YUC_REF", "main"),
        help="git ref to run the workflow on (default: $YUC_REF or %(default)s)",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=float(_env("YUC_INTERVAL", "86400")),
        help="poll interval in seconds when running as a daemon, default 1 day (default: %(default)s)",
    )
    parser.add_argument("--timeout", type=float, default=30.0, help="HTTP timeouts in seconds")
    parser.add_argument(
        "--state",
        default=_env("YUC_STATE", "~/.local/state/yuc-wiki-monitor/state.json"),
        help="path to the state file (default: $YUC_STATE or %(default)s)",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("GITHUB_TOKEN", ""),
        help="GitHub token with Actions: read/write (default: $GITHUB_TOKEN)",
    )
    parser.add_argument(
        "--once", action="store_true", help="check once and exit (for cron / systemd timer)"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="detect and print changes without calling GitHub or writing state",
    )
    parser.add_argument("--force", action="store_true", help="ignore stored ETag / Last-Modified")
    parser.add_argument("--verbose", "-v", action="store_true", help="debug logging")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handler = logging.StreamHandler()
    handler.setFormatter(
        UTC8Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S%z")
    )
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        handlers=[handler],
    )
    LOG.info(
        "monitor started: feed=%s repo=%s workflow=%s ref=%s interval=%.0fs",
        args.feed,
        args.repo,
        args.workflow,
        args.ref,
        args.interval,
    )
    if not args.token and not args.dry_run:
        LOG.warning("GITHUB_TOKEN is empty; changes will be detected but not triggered")

    try:
        while True:
            try:
                status = run_once(args)
                if status == "error" and args.once:
                    return 1
            except Exception as exc:  # keep the daemon alive
                LOG.error("check failed: %s", exc)
                if args.once:
                    return 1
            if args.once:
                return 0
            time.sleep(max(1.0, args.interval))
    except KeyboardInterrupt:
        LOG.info("stopped")
        return 0


if __name__ == "__main__":
    sys.exit(main())
