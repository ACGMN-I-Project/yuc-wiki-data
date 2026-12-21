"""HTML / Atom parsers for the four yuc.wiki sources (Schema v4).

Extracts semantic CSS classes (``type_a..e``, ``future_type_a..e``,
``type-m/o/s``, ``imgtext*``), platform icons, and merges weekly schedule
cards with detail cards on season pages into one unified item per anime.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from normalize import (
    classify_link,
    clean_episodes,
    clean_text,
    clean_time,
    clean_url,
    identify_stream,
    join_lines,
    make_stable_id,
    normalize_timestamp,
    normalize_title_key,
    parse_air_status,
    parse_box_office,
    parse_cast,
    parse_future_date,
    parse_origin,
    parse_release,
    parse_season_air_date,
    parse_sp_category,
    parse_staff,
    parse_weekday,
    parse_year_month,
    prune_empty,
    upgrade_https,
)

_WS_RE = re.compile(r"\s+")
_TIME_RE = re.compile(r"^\d{1,2}:\d{2}")
_DATE_RE = re.compile(r"\d{1,2}/\d{1,2}")


@dataclass
class ParsedPage:
    source_title: str
    items: list[dict[str, Any]]
    source_updated_at: str | None


# ---------------------------------------------------------------------------
# Generic DOM helpers
# ---------------------------------------------------------------------------

def make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def post_body(soup: BeautifulSoup) -> Tag:
    body = soup.select_one(".post-body")
    if body is None:
        raise ValueError("page has no .post-body section")
    return body


def element_lines(el: Tag | None) -> list[str]:
    """Return the visible text of *el* as cleaned lines (``<br>`` splits)."""
    if el is None:
        return []
    parts: list[str] = []

    def walk(node: Tag) -> None:
        for child in node.children:
            if isinstance(child, Comment):
                continue
            if isinstance(child, NavigableString):
                parts.append(str(child))
            elif isinstance(child, Tag):
                if child.name == "br":
                    parts.append("\n")
                elif child.name in ("script", "style"):
                    continue
                else:
                    walk(child)

    walk(el)
    lines: list[str] = []
    for raw in "".join(parts).split("\n"):
        line = _WS_RE.sub(" ", raw).strip()
        if line:
            lines.append(line)
    return lines


def get_text_line(el: Tag | None) -> str | None:
    if el is None:
        return None
    return join_lines(element_lines(el)) or None


def find_with_class_prefix(
    root: Tag | None,
    prefix: str,
    names: tuple[str, ...] | None = None,
) -> Tag | None:
    if root is None:
        return None
    for el in root.find_all(True):
        if names is not None and el.name not in names:
            continue
        if any(c.startswith(prefix) for c in (el.get("class") or [])):
            return el
    return None


def image_src(img: Tag | None) -> str | None:
    if img is None:
        return None
    src = (img.get("data-src") or img.get("src") or "").strip()
    return clean_url(src) if src else None


def page_title(soup: BeautifulSoup) -> str:
    el = soup.select_one("h1.post-title")
    title = join_lines(element_lines(el)) if el is not None else ""
    if not title and soup.title is not None:
        title = clean_text(soup.title.get_text(" ", strip=True).split("|")[0]) or ""
    return title or "untitled"


def extract_updated_at(soup: BeautifulSoup, body: Tag) -> str | None:
    """Extract the source's own last-updated timestamp."""
    intro = body.select_one("p.intro")
    if intro is not None:
        m = re.search(
            r"最后更新于[：:]\s*(\d{4})[/-](\d{1,2})[/-](\d{1,2})",
            intro.get_text(" ", strip=True),
        )
        if m:
            return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    for node in soup.select('time[itemprop="dateModified"]'):
        raw = node.get("datetime") or node.get_text(strip=True)
        iso = normalize_timestamp(raw)
        if iso and int(iso[:4]) >= 2015:
            return iso
    return None


def _clean_section_label(text: str | None) -> str | None:
    if not text:
        return None
    s = text.strip().strip("-—–").strip()
    return clean_text(s)


def _find_associated_image(el: Tag) -> str | None:
    """Find the poster image sitting in the float wrapper before *el*."""
    node: Tag | None = el
    for _ in range(3):
        if node is None:
            break
        sib = node.find_previous_sibling()
        if isinstance(sib, Tag):
            img = sib if sib.name == "img" else sib.find("img")
            if img is not None:
                src = image_src(img)
                if src:
                    return src
        parent = node.parent if isinstance(node.parent, Tag) else None
        if parent is None or parent.name in ("body", "html", "[document]"):
            break
        node = parent
    return None


def _extract_streams(container: Tag | None) -> list[dict[str, Any]]:
    if container is None:
        return []
    streams: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str | None]] = set()
    for a in container.find_all("a"):
        href = (a.get("href") or "").strip()
        if not href:
            continue
        img = a.find("img")
        icon = image_src(img)
        area_el = find_with_class_prefix(a, "area", ("p",))
        area_text = get_text_line(area_el) if area_el is not None else None
        raw_text = clean_text(a.get_text(" ", strip=True))
        item = identify_stream(icon, href, area_text, raw_text)
        if item is None:
            continue
        key = (item["url"], item["platform"], item.get("area"))
        if key in seen:
            continue
        seen.add(key)
        streams.append(item)
    return streams


def _merge_streams(
    primary: list[dict[str, Any]],
    secondary: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str | None]] = set()
    for item in (*primary, *secondary):
        key = (item["url"], item["platform"], item.get("area"))
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)
    return merged


# ---------------------------------------------------------------------------
# Season pages (/YYYYMM/)
# ---------------------------------------------------------------------------

def _parse_schedule_card(
    div_date: Tag,
    day: str | None,
    season_ym: str,
) -> dict[str, Any]:
    container = div_date.parent if isinstance(div_date.parent, Tag) else div_date
    table = container.find("table")
    title_el = (
        find_with_class_prefix(table, "date_title", ("td",))
        if table is not None
        else None
    )
    title = join_lines(element_lines(title_el)) or None

    div_classes = div_date.get("class") or []
    is_div_date_web = any(c == "div_date_" for c in div_classes)
    weekday, is_day_web = parse_weekday(day)
    is_web = is_div_date_web or is_day_web

    imgtext_el = find_with_class_prefix(div_date, "imgtext", ("p",))
    imgtext_classes = (imgtext_el.get("class") or []) if imgtext_el is not None else []
    imgtext_raw = get_text_line(imgtext_el)
    status, continuing = parse_air_status(imgtext_classes, imgtext_raw)
    time_val = clean_time(imgtext_raw)

    # Some older finished seasons place weekday like "周一" inside imgtext
    if weekday is None and imgtext_raw:
        wk_from_badge, _ = parse_weekday(imgtext_raw)
        if wk_from_badge is not None:
            weekday = wk_from_badge

    air_date_el = find_with_class_prefix(div_date, "imgep", ("p",))
    imgep_raw = get_text_line(air_date_el)
    start_date: str | None = None
    episodes: str | None = None
    if imgep_raw:
        if _DATE_RE.search(imgep_raw):
            start_date = parse_season_air_date(imgep_raw, season_ym)
        elif _TIME_RE.match(imgep_raw) and time_val is None:
            time_val = clean_time(imgep_raw)
        else:
            episodes = clean_episodes(imgep_raw)

    # Occasionally start date sits in imgtext (e.g. "10/21~")
    if start_date is None and imgtext_raw and _DATE_RE.search(imgtext_raw):
        start_date = parse_season_air_date(imgtext_raw, season_ym)

    air: dict[str, Any] = {}
    if weekday is not None:
        air["weekday"] = weekday
    if time_val:
        air["time"] = time_val
    if start_date:
        air["start"] = start_date
    if is_web:
        air["web"] = True

    return {
        "title": title,
        "cover": image_src(div_date.find("img")),
        "status": status,
        "continuing": continuing,
        "episodes": episodes,
        "air": air,
        "streams": _extract_streams(table),
    }


def _parse_detail_card(td_title_main: Tag) -> dict[str, Any]:
    table = td_title_main.find_parent("table")
    root = table if table is not None else td_title_main

    cn_el = find_with_class_prefix(root, "title_cn", ("p",))
    jp_el = find_with_class_prefix(root, "title_jp", ("p",))
    cn_text = join_lines(element_lines(cn_el)) or None
    jp_text = join_lines(element_lines(jp_el)) or None
    if cn_text is None and jp_text is None:
        cn_text = join_lines(element_lines(td_title_main)) or None

    origin: str | None = None
    origin_note: str | None = None
    tags: list[str] = []
    staff_lines: list[str] = []
    cast_lines: list[str] = []
    links: list[dict[str, str]] = []
    streams: list[dict[str, Any]] = []

    for td in root.find_all("td"):
        classes = td.get("class") or []
        if any(c.startswith("type_tag") for c in classes):
            txt = get_text_line(td)
            if txt:
                tags.extend(
                    part.strip() for part in re.split(r"[/／]", txt) if part.strip()
                )
            continue
        if any(c.startswith("type_") for c in classes) and origin is None:
            origin, origin_note = parse_origin(classes, get_text_line(td))
            continue
        if any(c.startswith("staff") for c in classes):
            staff_lines.extend(element_lines(td))
            continue
        if any(c.startswith("cast") for c in classes):
            cast_lines.extend(element_lines(td))
            continue
        if any(c.startswith("link_a") for c in classes):
            seen_links: set[str] = set()
            for a in td.find_all("a"):
                href = (a.get("href") or "").strip()
                if not href:
                    continue
                lbl = clean_text(a.get_text(" ", strip=True))
                link_item = classify_link(lbl, href)
                if link_item is not None and link_item["url"] not in seen_links:
                    seen_links.add(link_item["url"])
                    links.append(link_item)
            continue
        if any(c.startswith("link_b") for c in classes):
            streams.extend(_extract_streams(td))

    broadcast_raw: str | None = None
    broadcast_note: str | None = None
    for p in root.find_all("p"):
        classes = p.get("class") or []
        if any(c.startswith("broadcast_ex") for c in classes):
            val = get_text_line(p)
            if val:
                broadcast_note = clean_episodes(val)
        elif any(c.startswith("broadcast") for c in classes):
            val = get_text_line(p)
            if val:
                broadcast_raw = val

    air: dict[str, Any] = {}
    if broadcast_raw:
        air["raw"] = broadcast_raw
    if broadcast_note:
        air["note"] = broadcast_note

    return {
        "title": cn_text or jp_text or "untitled",
        "title_jp": jp_text,
        "cover": _find_associated_image(table if table is not None else td_title_main),
        "origin": origin,
        "origin_note": origin_note,
        "tags": tags,
        "air": air,
        "staff": parse_staff(staff_lines),
        "cast": parse_cast(cast_lines),
        "links": links,
        "streams": streams,
    }


def _parse_brief_card(div_future: Tag) -> dict[str, Any]:
    """Parse a season-page brief card (``div.future_div``: 动态漫/泡面番/限制级)."""
    root = div_future.parent if isinstance(div_future.parent, Tag) else div_future
    table = root.find("table")
    title_el = (
        find_with_class_prefix(table, "future_title", ("td",))
        if table is not None
        else None
    )
    title = join_lines(element_lines(title_el)) or "untitled"
    type_el = find_with_class_prefix(div_future, "future_type", ("p",))
    type_classes = (type_el.get("class") or []) if type_el is not None else []
    origin, origin_note = parse_origin(type_classes, get_text_line(type_el))
    date_el = find_with_class_prefix(div_future, "future_date", ("p",))
    brief_label = get_text_line(date_el)
    return {
        "title": title,
        "cover": image_src(div_future.find("img")),
        "origin": origin,
        "origin_note": origin_note,
        "brief": True,
        "brief_label": brief_label,
    }


def parse_season_page(html: str, season_ym: str) -> ParsedPage:
    soup = make_soup(html)
    body = post_body(soup)
    schedules: list[dict[str, Any]] = []
    details: list[dict[str, Any]] = []
    briefs: list[dict[str, Any]] = []
    day: str | None = None

    for el in body.find_all(True):
        classes = el.get("class") or []
        if el.name == "td" and "date2" in classes:
            day = get_text_line(el)
            continue
        if el.name == "div" and any(c.startswith("div_date") for c in classes):
            schedules.append(_parse_schedule_card(el, day, season_ym))
            continue
        if el.name == "td" and any(c.startswith("title_main") for c in classes):
            details.append(_parse_detail_card(el))
            continue
        if el.name == "div" and any(c.startswith("future_div") for c in classes):
            briefs.append(_parse_brief_card(el))

    # Index detail items for schedule merging: cover URL first, normalized title fallback
    by_cover: dict[str, dict[str, Any]] = {}
    by_title: dict[str, dict[str, Any]] = {}
    for item in details:
        if item.get("cover"):
            by_cover.setdefault(item["cover"], item)
        tk = normalize_title_key(item.get("title"))
        if tk:
            by_title.setdefault(tk, item)

    continuing_items: list[dict[str, Any]] = []
    for sched in schedules:
        target = by_cover.get(sched.get("cover") or "")
        if target is None:
            tk = normalize_title_key(sched.get("title"))
            if tk:
                target = by_title.get(tk)

        if target is not None:
            if sched.get("status"):
                target["status"] = sched["status"]
            if sched.get("episodes"):
                target["episodes"] = sched["episodes"]
            air = target.setdefault("air", {})
            sched_air = sched.get("air") or {}
            for k in ("weekday", "time", "start", "web"):
                if k in sched_air:
                    air[k] = sched_air[k]
            # Drop redundant raw text when weekday + start are both structured
            if "weekday" in air and "start" in air:
                air.pop("raw", None)
            # Avoid duplicating episode info into air.note when identical
            if target.get("episodes") and air.get("note") == target["episodes"]:
                air.pop("note", None)
            if sched.get("streams"):
                target["streams"] = _merge_streams(
                    sched["streams"], target.get("streams") or []
                )
        else:
            # Schedule-only card in this season -> continuing/carryover from earlier season
            c_item: dict[str, Any] = {
                "title": sched.get("title") or "untitled",
                "cover": sched.get("cover"),
                "continuing": True,
                "status": sched.get("status"),
                "episodes": sched.get("episodes"),
                "air": sched.get("air"),
                "streams": sched.get("streams"),
            }
            continuing_items.append(c_item)

    seen_ids: set[str] = set()
    final_items: list[dict[str, Any]] = []
    for raw_item in (*details, *continuing_items, *briefs):
        item_id = make_stable_id(
            season_ym, raw_item.get("title_jp"), raw_item.get("title"), seen_ids
        )
        ordered = {"id": item_id, **raw_item}
        final_items.append(prune_empty(ordered))

    return ParsedPage(
        source_title=page_title(soup),
        items=final_items,
        source_updated_at=extract_updated_at(soup, body),
    )


# ---------------------------------------------------------------------------
# Upcoming page (/new/)
# ---------------------------------------------------------------------------

def parse_upcoming_page(html: str) -> ParsedPage:
    soup = make_soup(html)
    body = post_body(soup)
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    bucket: str | None = None

    for el in body.find_all(True):
        classes = el.get("class") or []
        if el.name == "p" and any(c.startswith("future_intro") for c in classes):
            bucket = get_text_line(el)
            continue
        if el.name == "div" and any(c.startswith("future_div") for c in classes):
            root = el.parent if isinstance(el.parent, Tag) else el
            table = root.find("table")
            title_el = (
                find_with_class_prefix(table, "future_title", ("td",))
                if table is not None
                else None
            )
            title = join_lines(element_lines(title_el)) or "untitled"
            type_el = find_with_class_prefix(el, "future_type", ("p",))
            type_classes = (type_el.get("class") or []) if type_el is not None else []
            origin, origin_note = parse_origin(type_classes, get_text_line(type_el))
            date_el = find_with_class_prefix(el, "future_date", ("p",))
            year, season_start = parse_future_date(get_text_line(date_el))

            item_id = make_stable_id("upcoming", None, title, seen_ids)
            items.append(
                prune_empty(
                    {
                        "id": item_id,
                        "title": title,
                        "cover": image_src(el.find("img")),
                        "origin": origin or "other",
                        "origin_note": origin_note,
                        "year": year,
                        "season": season_start,
                        "bucket": bucket,
                    }
                )
            )

    return ParsedPage(
        source_title=page_title(soup),
        items=items,
        source_updated_at=extract_updated_at(soup, body),
    )


# ---------------------------------------------------------------------------
# Movie/OVA/OAD/SP page (/sp/)
# ---------------------------------------------------------------------------

def parse_sp_page(html: str) -> ParsedPage:
    soup = make_soup(html)
    body = post_body(soup)
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    section_ym: str | None = None

    for el in body.find_all(True):
        classes = el.get("class") or []
        if el.name == "p" and any(c.startswith("intro_sp") for c in classes):
            section_ym = parse_year_month(_clean_section_label(get_text_line(el)))
            continue
        if el.name == "div" and any(c.startswith("div_sp") for c in classes):
            container = el.parent if isinstance(el.parent, Tag) else el
            table = container.find("table")
            if table is None:
                continue
            title_el = find_with_class_prefix(table, "sp_title", ("td",))
            if title_el is None:
                continue
            title = join_lines(element_lines(title_el)) or "untitled"
            type_el = find_with_class_prefix(table, "type-", ("td",))
            type_classes = (type_el.get("class") or []) if type_el is not None else []
            category, fmt = parse_sp_category(type_classes, get_text_line(type_el))
            rel_el = find_with_class_prefix(table, "sp_release", ("td",))
            rel = parse_release(
                get_text_line(rel_el),
                default_year=int(section_ym[:4]) if section_ym else None,
            )
            item_id = make_stable_id("sp", None, title, seen_ids)
            items.append(
                prune_empty(
                    {
                        "id": item_id,
                        "title": title,
                        "cover": image_src(el.find("img")),
                        "category": category,
                        "format": fmt,
                        "date": rel["date"],
                        "date_end": rel["date_end"],
                        "date_note": rel["date_note"],
                        "date_raw": rel["date_raw"],
                    }
                )
            )

    return ParsedPage(
        source_title=page_title(soup),
        items=items,
        source_updated_at=extract_updated_at(soup, body),
    )


# ---------------------------------------------------------------------------
# Mainland theatrical anime movies (/movie/)
# ---------------------------------------------------------------------------

def parse_movie_page(html: str) -> ParsedPage:
    soup = make_soup(html)
    body = post_body(soup)
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    section_stage = "ended"

    for el in body.find_all(True):
        classes = el.get("class") or []
        if el.name == "p" and any(c.startswith("movie_intro") for c in classes):
            txt = clean_text((get_text_line(el) or "").rstrip("：: ")) or ""
            section_stage = "ended" if "结束" in txt else "showing"
            continue
        if el.name == "div" and any(c.startswith("div_sp") for c in classes):
            container = el.parent if isinstance(el.parent, Tag) else el
            table = container.find("table")
            if table is None:
                continue
            title_el = find_with_class_prefix(table, "movie_title", ("td",))
            if title_el is None:
                continue
            title = join_lines(element_lines(title_el)) or "untitled"
            type_el = find_with_class_prefix(table, "type-", ("td",))
            type_txt = get_text_line(type_el) or ""
            stage = "delayed" if "延期" in type_txt else section_stage
            rel_el = find_with_class_prefix(table, "movie_release", ("td",))
            box_el = find_with_class_prefix(table, "movie_box", ("td",))
            rel = parse_release(get_text_line(rel_el))
            box = parse_box_office(get_text_line(box_el))
            item_id = make_stable_id("movies", None, title, seen_ids)
            items.append(
                prune_empty(
                    {
                        "id": item_id,
                        "title": title,
                        "cover": image_src(el.find("img")),
                        "stage": stage,
                        "date": rel["date"],
                        "date_end": rel["date_end"],
                        "date_note": rel["date_note"],
                        "date_raw": rel["date_raw"],
                        "box_office": box,
                    }
                )
            )

    return ParsedPage(
        source_title=page_title(soup),
        items=items,
        source_updated_at=extract_updated_at(soup, body),
    )


# ---------------------------------------------------------------------------
# Atom feed
# ---------------------------------------------------------------------------

def parse_atom(xml_text: str) -> tuple[str | None, dict[str, str]]:
    """Return ``(feed_updated, {page_url_without_trailing_slash: updated})``."""
    root = ET.fromstring(xml_text)
    ns = "{http://www.w3.org/2005/Atom}"
    feed_updated = normalize_timestamp((root.findtext(ns + "updated") or "").strip())
    entries: dict[str, str] = {}
    for node in root.findall(ns + "entry"):
        link = node.find(ns + "link")
        href = (link.get("href") or "").strip() if link is not None else ""
        updated = normalize_timestamp((node.findtext(ns + "updated") or "").strip())
        if href and updated:
            entries[upgrade_https(href).rstrip("/")] = updated
    return feed_updated, entries
