"""Assemble parsed sources into Schema v4 data/*.json with diff-friendly writing."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from normalize import prune_empty
from parse import (
    ParsedPage,
    parse_atom,
    parse_movie_page,
    parse_season_page,
    parse_sp_page,
    parse_upcoming_page,
)

CANONICAL_BASE_URL = "https://yuc.wiki"
SCHEMA_VERSION = 4
AUTHOR = "長門有C"
AUTHOR_URL = "https://yuc.wiki/"
LICENSE_NAME = "CC BY-NC-SA 4.0"
LICENSE_URL = "https://creativecommons.org/licenses/by-nc-sa/4.0/"
MAX_COUNT_DROP_RATIO = 0.20


@dataclass
class SourceData:
    key: str
    doc_type: str
    season: str | None
    rel_path: str
    source_title: str
    source_url: str
    source_updated_at: str | None
    items: list[dict[str, Any]]


def assemble_sources(pages: dict[str, str]) -> list[SourceData]:
    """Parse fetched pages into deterministic v4 sources."""
    atom_entries: dict[str, str] = {}
    if pages.get("atom"):
        _, atom_entries = parse_atom(pages["atom"])

    def updated_for(page: ParsedPage, url: str) -> str | None:
        return page.source_updated_at or atom_entries.get(url.rstrip("/"))

    sources: list[SourceData] = []

    slugs = sorted(k[len("season:"):] for k in pages if k.startswith("season:"))
    for slug in slugs:
        ym = f"{slug[:4]}-{slug[4:]}"
        url = f"{CANONICAL_BASE_URL}/{slug}/"
        page = parse_season_page(pages[f"season:{slug}"], ym)
        sources.append(
            SourceData(
                key=f"seasons/{ym}",
                doc_type="season",
                season=ym,
                rel_path=f"seasons/{ym}.json",
                source_title=page.source_title,
                source_url=url,
                source_updated_at=updated_for(page, url),
                items=page.items,
            )
        )

    fixed = (
        ("new", "upcoming", "upcoming.json", "/new/", parse_upcoming_page),
        ("sp", "sp", "sp.json", "/sp/", parse_sp_page),
        ("movie", "movies", "movies.json", "/movie/", parse_movie_page),
    )
    for page_key, key, rel_path, path, parser in fixed:
        if page_key not in pages:
            continue
        url = CANONICAL_BASE_URL + path
        page = parser(pages[page_key])
        sources.append(
            SourceData(
                key=key,
                doc_type=key,
                season=None,
                rel_path=rel_path,
                source_title=page.source_title,
                source_url=url,
                source_updated_at=updated_for(page, url),
                items=page.items,
            )
        )
    return sources


def _dump_json(doc: dict[str, Any]) -> str:
    """Serialize *doc* as human-readable 2-space indented JSON."""
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


def _without_built_at(doc: dict[str, Any]) -> dict[str, Any]:
    d = dict(doc)
    d.pop("built_at", None)
    return d


def _write_doc(
    path: Path,
    doc: dict[str, Any],
    now_iso: str,
) -> tuple[bool, str]:
    """Write *doc* unless only ``built_at`` would change.

    Returns ``(changed, effective_built_at)``.
    """
    existing: dict[str, Any] | None = None
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, ValueError):
            existing = None

    if (
        existing is not None
        and isinstance(existing.get("built_at"), str)
        and _without_built_at(existing) == _without_built_at(doc)
    ):
        return False, existing["built_at"]

    to_write = dict(doc)
    to_write["built_at"] = now_iso
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(_dump_json(to_write), encoding="utf-8")
    os.replace(tmp_path, path)
    return True, now_iso


def _format_now(now: datetime | None) -> str:
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _existing_counts(out_dir: Path) -> dict[str, int]:
    index_path = out_dir / "index.json"
    if not index_path.exists():
        return {}
    try:
        doc = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read existing {index_path}: {exc}") from exc
    # Skip baseline comparison when migrating from an older schema version.
    if not isinstance(doc, dict) or doc.get("v") != SCHEMA_VERSION:
        return {}
    endpoints = doc.get("endpoints")
    if not isinstance(endpoints, dict):
        raise ValueError(f"invalid existing {index_path}: missing endpoints")
    counts: dict[str, int] = {}
    for key in ("upcoming", "sp", "movies", "catalog"):
        rec = endpoints.get(key)
        if (
            isinstance(rec, dict)
            and isinstance(rec.get("path"), str)
            and isinstance(rec.get("count"), int)
        ):
            counts[rec["path"]] = rec["count"]
    for rec in endpoints.get("seasons") or []:
        if (
            isinstance(rec, dict)
            and isinstance(rec.get("path"), str)
            and isinstance(rec.get("count"), int)
        ):
            counts[rec["path"]] = rec["count"]
    return counts


def validate_sources(sources: list[SourceData], out_dir: Path) -> None:
    """Refuse to write empty or abruptly shrunken data sets."""
    if not sources:
        raise ValueError("refusing to write: no sources parsed")
    empty = sorted(source.key for source in sources if not source.items)
    if empty:
        raise ValueError(
            "refusing to write: source(s) returned 0 items: " + ", ".join(empty)
        )
    current = {source.rel_path: len(source.items) for source in sources}
    current["catalog.json"] = sum(len(source.items) for source in sources)
    previous = _existing_counts(out_dir)
    if not previous:
        return
    dropped: list[str] = []
    for path, old_count in sorted(previous.items()):
        if old_count <= 0:
            continue
        new_count = current.get(path, 0)
        if new_count < old_count * (1.0 - MAX_COUNT_DROP_RATIO):
            pct = (old_count - new_count) / old_count * 100
            dropped.append(f"{path}: {old_count} -> {new_count} (-{pct:.1f}%)")
    if dropped:
        raise ValueError(
            f"refusing to write: item count dropped by more than "
            f"{MAX_COUNT_DROP_RATIO:.0%}: " + "; ".join(dropped)
        )


def _to_catalog_item(source: SourceData, item: dict[str, Any]) -> dict[str, Any]:
    if source.doc_type == "season":
        category = "tv"
        date = source.season
        status = item.get("status")
    elif source.doc_type == "upcoming":
        category = "tv"
        date = item.get("season") or (
            str(item["year"]) if item.get("year") is not None else None
        )
        status = None
    elif source.doc_type == "sp":
        category = item.get("category") or "sp"
        date = item.get("date")
        status = None
    else:  # movies
        category = "movie"
        date = item.get("date")
        status = item.get("stage")

    return prune_empty(
        {
            "id": item["id"],
            "src": source.key,
            "title": item["title"],
            "title_jp": item.get("title_jp"),
            "cover": item.get("cover"),
            "origin": item.get("origin"),
            "category": category,
            "tags": item.get("tags"),
            "date": date,
            "status": status,
        }
    )


def build_outputs(
    sources: list[SourceData],
    output_dir: Path | str,
    *,
    now: datetime | None = None,
) -> list[Path]:
    """Render every v4 JSON file under *output_dir*; return changed paths."""
    out_dir = Path(output_dir)
    validate_sources(sources, out_dir)
    now_iso = _format_now(now)
    changed: list[Path] = []
    catalog_items: list[dict[str, Any]] = []
    season_metas: list[dict[str, Any]] = []
    fixed_metas: dict[str, dict[str, Any]] = {}

    for source in sources:
        doc: dict[str, Any] = {
            "v": SCHEMA_VERSION,
            "type": source.doc_type,
        }
        if source.season is not None:
            doc["season"] = source.season
        doc["source_url"] = source.source_url
        if source.source_updated_at is not None:
            doc["updated_at"] = source.source_updated_at
        doc["built_at"] = None
        doc["count"] = len(source.items)
        doc["items"] = source.items

        path = out_dir / source.rel_path
        wrote, built_at = _write_doc(path, doc, now_iso)
        if wrote:
            changed.append(path)

        meta: dict[str, Any] = {}
        if source.season is not None:
            meta["season"] = source.season
        meta["path"] = source.rel_path
        meta["source_url"] = source.source_url
        if source.source_updated_at is not None:
            meta["updated_at"] = source.source_updated_at
        meta["built_at"] = built_at
        meta["count"] = len(source.items)

        if source.doc_type == "season":
            season_metas.append(meta)
        else:
            fixed_metas[source.doc_type] = meta

        for item in source.items:
            catalog_items.append(_to_catalog_item(source, item))

    catalog_path = out_dir / "catalog.json"
    catalog_doc: dict[str, Any] = {
        "v": SCHEMA_VERSION,
        "built_at": None,
        "count": len(catalog_items),
        "items": catalog_items,
    }
    wrote, catalog_built_at = _write_doc(catalog_path, catalog_doc, now_iso)
    if wrote:
        changed.append(catalog_path)

    endpoints: dict[str, Any] = {
        "catalog": {
            "path": "catalog.json",
            "built_at": catalog_built_at,
            "count": len(catalog_items),
        },
    }
    for key in ("upcoming", "sp", "movies"):
        if key in fixed_metas:
            endpoints[key] = fixed_metas[key]
    endpoints["seasons"] = season_metas

    index_path = out_dir / "index.json"
    index_doc: dict[str, Any] = {
        "v": SCHEMA_VERSION,
        "built_at": None,
        "attribution": {
            "author": AUTHOR,
            "url": AUTHOR_URL,
            "license": LICENSE_NAME,
            "license_url": LICENSE_URL,
        },
        "total": len(catalog_items),
        "endpoints": endpoints,
    }
    wrote, _ = _write_doc(index_path, index_doc, now_iso)
    if wrote:
        changed.append(index_path)

    legacy_all = out_dir / "all.json"
    if legacy_all.exists():
        legacy_all.unlink()

    return changed
