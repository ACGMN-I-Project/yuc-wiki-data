"""Normalization and data-cleaning helpers for Schema v4.

All functions are pure and deterministic so generated JSON stays stable
between runs (important for ``git diff`` based change detection).
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

FUTURE_DATE_RE = re.compile(r"^(\d{4})([春夏秋冬])?$")
SEASON_START_MONTH = {"春": "04", "夏": "07", "秋": "10", "冬": "01"}

_WS_RE = re.compile(r"\s+")
_TITLE_NORM_RE = re.compile(r"[\s\-—–·・:：/／!！?？,，.。'\"“”‘’()（）\[\]【】~～]+")
# Only accept plausible years (19xx / 20xx / 21xx) so source typos such as
# "20262/20" are left untouched instead of producing nonsense dates.
_FULL_DATE_RE = re.compile(r"((?:19|20|21)\d{2})/(\d{1,2})/(\d{1,2})")
_YEAR_MONTH_RE = re.compile(r"((?:19|20|21)\d{2})/(\d{1,2})月?(?![\d/])")
_YEAR_MONTH_CN_RE = re.compile(r"(\d{4})年(\d{1,2})月")
_RANGE_TAIL_RE = re.compile(r"~\s*(?:((?:19|20|21)\d{2})/)?(\d{1,2})/(\d{1,2})")
_MONTH_DAY_RE = re.compile(
    r"(?<!\d)(\d{1,2})/(\d{1,2})(?:\s*[-~]\s*(\d{1,2})/(\d{1,2}))?(?!\d)"
)
_TIME_RE = re.compile(r"^(\d{1,2}:\d{2})")
_BOX_RE = re.compile(r"^(.*?)￥\s*([0-9]+(?:\.[0-9]+)?)\s*(亿|万)?")
_STAFF_SPLIT_RE = re.compile(r"^([^：:]{1,30})[：:]\s*(.*)$")
_STAFF_ROLE_WORDS = frozenset(
    {
        "原作",
        "脚本",
        "导演",
        "编剧",
        "音乐",
        "动画制作",
        "人设",
        "总作监",
        "副导演",
        "原案",
        "制作",
        "系列构成",
        "总导演",
    }
)
_ETC_RE = re.compile(r"\s+等$")

# Source CSS letter suffix -> canonical Origin enum.
_ORIGIN_BY_CODE = {
    "a": "original",
    "b": "manga",
    "c": "novel",
    "d": "game",
    "e": "other",
}

_ORIGIN_STANDARD_LABELS: dict[str, frozenset[str]] = {
    "original": frozenset({"原创", "原创动画"}),
    "manga": frozenset({"漫改", "漫画改编", "漫画改编动画"}),
    "novel": frozenset({"小说改", "小说改编", "小说改编动画"}),
    "game": frozenset({"游戏改", "游戏改编", "游戏改编动画"}),
    "other": frozenset({"其他", "其他题材改编", "其他题材改编动画"}),
}

_WEEKDAY_MAP = (
    ("周一", 1),
    ("周二", 2),
    ("周三", 3),
    ("周四", 4),
    ("周五", 5),
    ("周六", 6),
    ("周日", 7),
)

# Fixed platform icon filenames observed on yuc.wiki.
_PLATFORM_BY_ICON: dict[str, str] = {
    "c2c2b4b458991a52260503b0e828831c2b6109f1.jpg": "bilibili",
    "d06ad4b201012067db7d59c9dedfadeb6da75cf3.jpg": "bahamut",
    "2df96e098b32337c2eee4217b43115886834f051.jpg": "iqiyi",
    "f2c9d88cce95d8e76092f0f5fc526d2ee234e376.jpg": "netflix",
    "e82b7187f4fa8a58b96ac64e703809e8c0bbb291.jpg": "tencent",
    "3c082224c13393ee8311aef6986e1457bf7d73ab.jpg": "youku",
    "035ac2d2b4c37e3f8587a5bd2c2f98be0ed52b6e.jpg": "acfun",
    "dec51811ba1216627f761e1a730be1f3512995925.jpg": "crunchyroll",
    "e04dca678983c7b170dd0eb676a034ef512995925.jpg": "viu",
    "1afc33a9382fc5b287bc01fe4af920e5512995925.jpg": "disney_plus",
    "6cd55e44374528f5571fef8668480aee512995925.jpg": "prime_video",
    "e04d308cd50f902f745d5d7520b616258c2e3651.jpg": "mgtv",
    "ce7905667e944e5b1f22cf15e5066b5691a58c89.jpg": "migu",
}

_PLATFORM_BY_HOST: tuple[tuple[str, str], ...] = (
    ("bilibili.com", "bilibili"),
    ("gamer.com.tw", "bahamut"),
    ("netflix.com", "netflix"),
    ("iqiyi.com", "iqiyi"),
    ("iq.com", "iqiyi"),
    ("qq.com", "tencent"),
    ("youku.com", "youku"),
    ("acfun.cn", "acfun"),
    ("crunchyroll.com", "crunchyroll"),
    ("viu.com", "viu"),
    ("disneyplus.com", "disney_plus"),
    ("disney.co.jp", "disney_plus"),
    ("primevideo.com", "prime_video"),
    ("amazon.co.jp", "prime_video"),
    ("amazon.com", "prime_video"),
    ("mgtv.com", "mgtv"),
    ("miguvideo.com", "migu"),
    ("youtube.com", "youtube"),
    ("youtu.be", "youtube"),
)

_VALID_AREAS = frozenset(
    {"大陆", "港台", "台湾", "香港", "港澳台", "环大陆", "环大陆/环日本"}
)

_SP_FORMAT_FIXES = {
    "Moive": "Movie",
    "moive": "Movie",
}


def clean_text(value: str | None) -> str | None:
    """Collapse whitespace (including full-width spaces) and strip."""
    if value is None:
        return None
    s = _WS_RE.sub(" ", value.replace("\xa0", " ")).strip()
    return s or None


def join_lines(lines: list[str]) -> str:
    return clean_text(" ".join(lines)) or ""


def to_halfwidth_alnum(text: str) -> str:
    """Convert full-width ASCII letters/digits (e.g. ``ＣＧ导演``) to ASCII."""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if (
            0xFF10 <= code <= 0xFF19  # ０-９
            or 0xFF21 <= code <= 0xFF3A  # Ａ-Ｚ
            or 0xFF41 <= code <= 0xFF5A  # ａ-ｚ
        ):
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def clean_url(url: str | None) -> str | None:
    """Validate and upgrade a URL to https://; drop placeholder/broken hrefs."""
    if not url:
        return None
    s = url.strip()
    if s.startswith("//"):
        s = "https:" + s
    elif s.startswith("http://"):
        s = "https://" + s[len("http://"):]
    if not s.startswith("https://"):
        return None
    parsed = urlparse(s)
    if not parsed.netloc or "." not in parsed.netloc:
        return None
    return s


def upgrade_https(url: str | None) -> str | None:
    """Upgrade http:// URLs to https:// (kept for Atom feed keys)."""
    if not url:
        return url
    s = url.strip()
    if s.startswith("http://"):
        return "https://" + s[len("http://"):]
    return s


def prune_empty(obj: Any) -> Any:
    """Recursively omit None, empty strings, empty lists, and empty dicts."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            v2 = prune_empty(v)
            if v2 is None or v2 == "" or v2 == [] or v2 == {}:
                continue
            out[k] = v2
        return out
    if isinstance(obj, list):
        out_list = []
        for item in obj:
            v2 = prune_empty(item)
            if v2 is None or v2 == "" or v2 == [] or v2 == {}:
                continue
            out_list.append(v2)
        return out_list
    return obj


def normalize_title_key(title: str | None) -> str:
    """Return a punctuation-free lowercase key for matching titles."""
    if not title:
        return ""
    s = to_halfwidth_alnum(clean_text(title) or "").lower()
    return _TITLE_NORM_RE.sub("", s)


def make_stable_id(
    scope: str,
    title_jp: str | None,
    title: str | None,
    seen: set[str],
) -> str:
    """Generate a deterministic short ID ``<scope>:<sha1[:8]>``."""
    basis = to_halfwidth_alnum(clean_text(title_jp) or clean_text(title) or "untitled").lower()
    digest = hashlib.sha1(f"{scope}\0{basis}".encode("utf-8")).hexdigest()[:8]
    base = f"{scope}:{digest}"
    candidate = base
    n = 2
    while candidate in seen:
        candidate = f"{base}-{n}"
        n += 1
    seen.add(candidate)
    return candidate


def parse_origin(
    css_classes: list[str] | tuple[str, ...],
    raw_text: str | None,
) -> tuple[str | None, str | None]:
    """Resolve ``(origin_enum, origin_note)`` from CSS classes and text.

    CSS ``type_a..e`` / ``future_type_a..e`` encodes the author's exact
    5-category taxonomy. ``origin_note`` is only emitted when the raw label
    carries more specific nuance than the canonical category name.
    """
    compact = re.sub(r"\s+", "", clean_text(raw_text) or "")
    # Explicit "其他" overrides stale template CSS classes on brief cards.
    if compact in _ORIGIN_STANDARD_LABELS["other"]:
        return "other", None

    origin: str | None = None
    for cls in css_classes:
        m = re.match(r"^(?:future_)?type_([a-e])(?:$|_|\d)", cls)
        if m:
            origin = _ORIGIN_BY_CODE[m.group(1)]
            break

    if origin is None and compact:
        if "原创" in compact:
            origin = "original"
        elif "漫" in compact:
            origin = "manga"
        elif "小说" in compact:
            origin = "novel"
        elif "游戏" in compact:
            origin = "game"
        else:
            origin = "other"

    if not compact:
        return origin, None

    if origin and compact in _ORIGIN_STANDARD_LABELS.get(origin, ()):
        return origin, None

    # Strip redundant trailing "动画" from niche origin notes like "游戏衍生动画".
    note = compact[:-2] if compact.endswith("动画") and len(compact) > 3 else compact
    if origin and note in _ORIGIN_STANDARD_LABELS.get(origin, ()):
        return origin, None
    return origin, note or None


def parse_sp_category(
    css_classes: list[str] | tuple[str, ...],
    raw_text: str | None,
) -> tuple[str, str | None]:
    """Resolve ``(category, format)`` for ``/sp/`` from CSS ``type-m/o/s``."""
    category: str | None = None
    for cls in css_classes:
        if cls.startswith("type-m"):
            category = "movie"
            break
        if cls.startswith("type-o"):
            category = "ova"
            break
        if cls.startswith("type-s"):
            category = "sp"
            break

    fmt = clean_text(raw_text)
    if fmt:
        fmt = fmt.strip('"\'“”‘’').strip()
        fmt = _SP_FORMAT_FIXES.get(fmt, fmt)

    if category is None:
        low = (fmt or "").lower()
        if "movie" in low or "剧场" in low:
            category = "movie"
        elif "ova" in low or "oad" in low:
            category = "ova"
        else:
            category = "sp"

    return category, fmt or None


def parse_weekday(day_label: str | None) -> tuple[int | None, bool]:
    """Parse a weekly schedule section header into ``(weekday, is_web)``."""
    s = clean_text(day_label)
    if not s:
        return None, False
    for prefix, num in _WEEKDAY_MAP:
        if prefix in s:
            return num, False
    if "网络" in s:
        return None, True
    return None, False


def parse_air_status(
    imgtext_classes: list[str] | tuple[str, ...],
    raw_text: str | None,
) -> tuple[str | None, bool]:
    """Resolve ``(status, continuing)`` from schedule overlay badge."""
    continuing = any(c == "imgtext5" for c in imgtext_classes)
    s = clean_text(raw_text)
    if s:
        if s in ("完结", "已完结"):
            return "finished", continuing
        if "暂完" in s:
            return "hiatus", continuing
        if "延期" in s:
            return "delayed", continuing
        if "分割" in s:
            return "split", continuing
        if s in ("连载中", "续播") or _TIME_RE.match(s):
            return "airing", continuing

    if any(c.startswith("imgtext2") for c in imgtext_classes):
        return "finished", continuing
    if any(c.startswith("imgtext3") for c in imgtext_classes):
        return "delayed", continuing
    return None, continuing


def clean_time(raw: str | None) -> str | None:
    """Normalize ``20:30~`` into ``20:30``."""
    s = clean_text(raw)
    if not s:
        return None
    m = _TIME_RE.match(s)
    return m.group(1) if m else None


def clean_episodes(raw: str | None) -> str | None:
    """Strip outer parentheses from episode notes like ``(全12话)``."""
    s = clean_text(raw)
    if not s:
        return None
    if (s.startswith("(") and s.endswith(")")) or (
        s.startswith("（") and s.endswith("）")
    ):
        inner = s[1:-1].strip()
        if inner and "(" not in inner and ")" not in inner:
            return inner
    return s


def parse_season_air_date(raw: str | None, season_ym: str) -> str | None:
    """Resolve a season schedule ``M/D~`` date into ISO ``YYYY-MM-DD``."""
    s = clean_text(raw)
    if not s:
        return None
    fm = _FULL_DATE_RE.search(s)
    if fm:
        y, m, d = int(fm.group(1)), int(fm.group(2)), int(fm.group(3))
        if 1 <= m <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{m:02d}-{d:02d}"
    md = _MONTH_DAY_RE.search(s)
    if not md:
        return None
    month, day = int(md.group(1)), int(md.group(2))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    sy, sm = int(season_ym[:4]), int(season_ym[5:7])
    season_idx = sy * 12 + sm
    best_year = min(
        (sy - 1, sy, sy + 1),
        key=lambda y: abs((y * 12 + month) - season_idx),
    )
    return f"{best_year:04d}-{month:02d}-{day:02d}"


def parse_staff(lines: list[str]) -> dict[str, str]:
    """Parse staff lines into an ordered ``{role: value}`` mapping.

    Handles:
    - ``role：value`` lines (keys normalized to half-width ASCII alnum)
    - continuation lines without a colon appended to the preceding role
    - stacked shared-person roles (e.g. ``原作`` / ``导演：赤根和树`` / ``脚本``)
    - duplicate roles merged with ``" / "``
    - zero ``None`` values in output
    """
    staff: dict[str, str] = {}
    pending_roles: list[str] = []
    last_key: str | None = None
    last_value: str | None = None

    def assign(role: str, value: str) -> None:
        if role in staff:
            if value not in staff[role].split(" / "):
                staff[role] = f"{staff[role]} / {value}"
        else:
            staff[role] = value

    for raw in lines:
        line = clean_text(raw)
        if not line:
            continue
        m = _STAFF_SPLIT_RE.match(line)
        if m:
            key = to_halfwidth_alnum(clean_text(m.group(1)) or "")
            if not key:
                continue
            value = clean_text(m.group(2))
            if value:
                for p_role in pending_roles:
                    assign(p_role, value)
                pending_roles.clear()
                assign(key, value)
                last_key = key
                last_value = value
            else:
                pending_roles.append(key)
        elif line in _STAFF_ROLE_WORDS:
            role = to_halfwidth_alnum(line)
            if last_value is not None and not pending_roles:
                assign(role, last_value)
                last_key = role
            else:
                pending_roles.append(role)
        elif last_key is not None and last_key in staff:
            staff[last_key] = f"{staff[last_key]} {line}"
            last_value = staff[last_key]
        else:
            pending_roles.append(to_halfwidth_alnum(line))

    return staff


def _split_cast_role(line: str) -> tuple[str | None, str]:
    depth = 0
    for i, ch in enumerate(line):
        if ch in "(（":
            depth += 1
        elif ch in ")）":
            depth = max(0, depth - 1)
        elif ch in "：:" and depth == 0:
            role = clean_text(line[:i])
            if role:
                return role, clean_text(line[i + 1:]) or ""
            break
    return None, line


def parse_cast(lines: list[str]) -> list[str]:
    """Parse cast lines into compact ``string[]``.

    ``角色：声优`` becomes ``"角色: 声优"`` (trailing ``等`` stripped);
    role-less lines split on whitespace into individual actor names unless
    they contain parenthesized notes.
    """
    cast: list[str] = []
    for raw in lines:
        line = clean_text(raw)
        if not line:
            continue
        role, value = _split_cast_role(line)
        if role is not None:
            value = _ETC_RE.sub("", value).strip()
            if value:
                cast.append(f"{role}: {value}")
            continue
        if "(" in line or "（" in line:
            cleaned = _ETC_RE.sub("", line).strip()
            if cleaned:
                cast.append(cleaned)
            continue
        for token in line.split():
            if token != "等":
                cast.append(token)
    return cast


def classify_link(label: str | None, url: str) -> dict[str, str] | None:
    """Validate URL and classify a detail-card link into ``LinkItem``."""
    valid_url = clean_url(url)
    if not valid_url:
        return None
    lbl = to_halfwidth_alnum(clean_text(label) or "")
    host = urlparse(valid_url).netloc.lower()

    if lbl in ("动画官网", "官网", "官方网站"):
        return {"kind": "official", "url": valid_url}
    if "PV" in lbl.upper() or lbl.startswith("预告"):
        item: dict[str, str] = {"kind": "pv", "url": valid_url}
        if lbl.upper() != "PV":
            item["label"] = lbl
        return item
    if lbl.upper().startswith("CM"):
        item = {"kind": "cm", "url": valid_url}
        if lbl.upper() != "CM":
            item["label"] = lbl
        return item
    if "推" in lbl or host in ("twitter.com", "x.com", "www.twitter.com", "www.x.com"):
        item = {"kind": "x", "url": valid_url}
        if lbl and lbl not in ("动画官推", "官方推特", "官推", "X", "Twitter"):
            item["label"] = lbl
        return item
    if "→" in lbl or "期" in lbl or "正片" in lbl:
        cleaned = lbl.rstrip("→").strip()
        item = {"kind": "related", "url": valid_url}
        if cleaned:
            item["label"] = cleaned
        return item

    item = {"kind": "other", "url": valid_url}
    if lbl:
        item["label"] = lbl
    return item


def identify_stream(
    icon_src: str | None,
    url: str | None,
    area_text: str | None,
    raw_text: str | None,
) -> dict[str, Any] | None:
    """Build a normalized ``StreamItem`` using platform icon + URL domain."""
    valid_url = clean_url(url)
    if not valid_url:
        return None

    platform: str | None = None
    if icon_src:
        fname = icon_src.rsplit("/", 1)[-1].split("?", 1)[0]
        platform = _PLATFORM_BY_ICON.get(fname)

    if platform is None:
        host = urlparse(valid_url).netloc.lower()
        for suffix, name in _PLATFORM_BY_HOST:
            if host == suffix or host.endswith("." + suffix):
                platform = name
                break

    item: dict[str, Any] = {
        "platform": platform or "other",
        "url": valid_url,
    }

    area_clean = clean_text(area_text)
    if area_clean:
        stripped = area_clean.strip("()（）").strip()
        if stripped in _VALID_AREAS:
            item["area"] = stripped

    if raw_text and "独家" in raw_text:
        item["exclusive"] = True

    return item


def normalize_timestamp(value: str | None) -> str | None:
    """Convert an ISO 8601 timestamp to UTC ``YYYY-MM-DDTHH:MM:SSZ``."""
    if not value:
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_future_date(label: str | None) -> tuple[int | None, str | None]:
    """Parse an upcoming label like ``2027春`` or ``2027`` into ``(year, YYYY-MM)``."""
    if not label:
        return None, None
    m = FUTURE_DATE_RE.match(clean_text(label) or "")
    if not m:
        return None, None
    year = int(m.group(1))
    zh = m.group(2)
    if not zh:
        return year, None
    return year, f"{year:04d}-{SEASON_START_MONTH[zh]}"


def parse_year_month(label: str | None) -> str | None:
    """Parse ``2026年12月`` into ``2026-12``."""
    if not label:
        return None
    m = _YEAR_MONTH_CN_RE.search(label)
    if not m:
        return None
    year, month = int(m.group(1)), int(m.group(2))
    if not 1 <= month <= 12:
        return None
    return f"{year:04d}-{month:02d}"


def parse_release(
    raw: str | None, default_year: int | None = None
) -> dict[str, str | None]:
    """Parse a release / air-date string into ``date``, ``date_end``, ``date_note``, ``date_raw``.

    ``date_raw`` is only populated as a fallback when ``date`` cannot be parsed.
    """
    s = clean_text(raw)
    result: dict[str, str | None] = {
        "date": None,
        "date_end": None,
        "date_note": None,
        "date_raw": None,
    }
    if not s:
        return result

    remainder = s
    m = _FULL_DATE_RE.search(s)
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        consumed_end = m.end()
        if 1 <= month <= 12 and 1 <= day <= 31:
            result["date"] = f"{year:04d}-{month:02d}-{day:02d}"
            rm = _RANGE_TAIL_RE.match(s[m.end():])
            if rm:
                if rm.group(1):
                    end_year = int(rm.group(1))
                else:
                    end_month = int(rm.group(2))
                    end_year = year + (1 if end_month < month else 0)
                em, ed = int(rm.group(2)), int(rm.group(3))
                if 1 <= em <= 12 and 1 <= ed <= 31:
                    result["date_end"] = f"{end_year:04d}-{em:02d}-{ed:02d}"
                    consumed_end = m.end() + rm.end()
        remainder = s[:m.start()] + " " + s[consumed_end:]
    else:
        ym = _YEAR_MONTH_RE.search(s)
        if ym:
            year, month = int(ym.group(1)), int(ym.group(2))
            if 1 <= month <= 12:
                result["date"] = f"{year:04d}-{month:02d}"
                remainder = s[:ym.start()] + " " + s[ym.end():]
        elif default_year is not None:
            md = _MONTH_DAY_RE.search(s)
            if md:
                month, day = int(md.group(1)), int(md.group(2))
                if 1 <= month <= 12 and 1 <= day <= 31:
                    result["date"] = f"{default_year:04d}-{month:02d}-{day:02d}"
                    if md.group(3):
                        em, ed = int(md.group(3)), int(md.group(4))
                        if 1 <= em <= 12 and 1 <= ed <= 31:
                            ey = default_year + (1 if em < month else 0)
                            result["date_end"] = f"{ey:04d}-{em:02d}-{ed:02d}"
                    remainder = s[:md.start()] + " " + s[md.end():]

    if result["date"] is None:
        result["date_raw"] = s
        return result

    note = _FULL_DATE_RE.sub(" ", remainder)
    note = _YEAR_MONTH_RE.sub(" ", note)
    note = note.replace("~", " ")
    result["date_note"] = clean_text(note)
    return result


def parse_box_office(raw: str | None) -> dict[str, Any] | None:
    """Parse ``内地总票房￥6.78亿`` into ``{"cny_wan": 67800, "kind"?: ...}``."""
    s = clean_text(raw)
    if not s:
        return None
    m = _BOX_RE.match(s)
    if not m:
        return None
    kind = clean_text(m.group(1))
    value = float(m.group(2))
    unit = m.group(3) or "万"
    factor = 10000.0 if unit == "亿" else 1.0
    cny_wan = round(value * factor, 4)
    if cny_wan.is_integer():
        cny_wan_val: int | float = int(cny_wan)
    else:
        cny_wan_val = cny_wan
    box: dict[str, Any] = {"cny_wan": cny_wan_val}
    if kind and kind != "内地总票房":
        box["kind"] = kind
    return box
