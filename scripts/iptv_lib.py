#!/usr/bin/env python3
"""Core library for IPTV-RU-merged playlist parsing, normalization, scoring, and generation.

Designed to run with zero mandatory third-party packages (uses PyYAML/requests if installed,
with clean standard-library fallbacks for restricted environments).
"""

from __future__ import annotations

import concurrent.futures
import copy
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import yaml as _pyyaml  # type: ignore
except ImportError:  # pragma: no cover
    _pyyaml = None

try:
    import requests as _requests  # type: ignore
except ImportError:  # pragma: no cover
    _requests = None


GROUP_ORDER: list[str] = [
    "Федеральные каналы",
    "Новости и информация",
    "Кино и сериалы",
    "Познавательные и наука",
    "Детские и мультфильмы",
    "Спортивные",
    "Музыкальные",
    "Развлекательные и хобби",
    "Региональные каналы",
    "Религиозные",
    "Телемагазины",
    "Радио и веб-камеры",
]

GROUP_INDEX: dict[str, int] = {g: i for i, g in enumerate(GROUP_ORDER)}

TRUSTED_CDN_DOMAINS: tuple[str, ...] = (
    "smotrim.ru",
    "cdn.ntv.ru",
    "cdn-dvr.ntv.ru",
    "cdnvideo.ru",
    "mediacdn.ru",
    "ngenix.net",
    "uplink.kz",
    "cinerama.uz",
)

BAD_PICON_SLUGS: set[str] = {
    "18",
    "hustler-tv",
}

IPTVX_PICON_PREFIX = "https://iptvx.one/picons/"

# Explicit catalog overrides required to fix known defects in the reference playlist.
CATALOG_BUGFIX_OVERRIDES: dict[str, dict[str, Any]] = {
    "horrortv": {
        "tvg_id": "horrortv",
        "tvg_name": "Horror TV",
        "tvg_logo": "",
        "group_title": "Кино и сериалы",
    },
    "rentv": {
        "tvg_id": "rentv",
        "tvg_name": "РЕН ТВ",
        "tvg_logo": "https://iptvx.one/picons/rentv.png",
        "group_title": "Федеральные каналы",
    },
    "rentv-int": {
        "tvg_id": "rentv-int",
        "tvg_name": "РЕН ТВ International",
        "tvg_logo": "https://iptvx.one/picons/rentv-int.png",
        "group_title": "Федеральные каналы",
    },
    "avto24": {
        "tvg_id": "avto24",
        "tvg_name": "Авто24",
        "tvg_logo": "https://iptvx.one/picons/avto24.png",
        "group_title": "Познавательные и наука",
    },
    "domashnie-zhivotnye": {
        "tvg_id": "domashnie-zhivotnye",
        "tvg_name": "Домашние животные",
        "tvg_logo": "https://iptvx.one/picons/domashnie-zhivotnye.png",
        "group_title": "Познавательные и наука",
    },
}

# Mapping from donor group names (English or Russian) to the 12 canonical Russian groups.
DONOR_GROUP_MAP: dict[str, str] = {
    # Russian exact / variants
    "федеральные каналы": "Федеральные каналы",
    "федеральные": "Федеральные каналы",
    "общероссийские": "Федеральные каналы",
    "основные": "Федеральные каналы",
    "эфирные": "Федеральные каналы",
    "новости и информация": "Новости и информация",
    "новости": "Новости и информация",
    "информационные": "Новости и информация",
    "бизнес": "Новости и информация",
    "кино и сериалы": "Кино и сериалы",
    "кино": "Кино и сериалы",
    "кинозалы": "Кино и сериалы",
    "фильмовые": "Кино и сериалы",
    "vf & uz": "Кино и сериалы",
    "4к (ultrahd)": "Кино и сериалы",
    "сериалы": "Кино и сериалы",
    "фильмы": "Кино и сериалы",
    "познавательные и наука": "Познавательные и наука",
    "познавательные": "Познавательные и наука",
    "наука": "Познавательные и наука",
    "документальные": "Познавательные и наука",
    "образовательные": "Познавательные и наука",
    "путешествия": "Познавательные и наука",
    "природа": "Познавательные и наука",
    "авто": "Познавательные и наука",
    "детские и мультфильмы": "Детские и мультфильмы",
    "детские": "Детские и мультфильмы",
    "мультфильмы": "Детские и мультфильмы",
    "спортивные": "Спортивные",
    "спорт": "Спортивные",
    "музыкальные": "Музыкальные",
    "музыка": "Музыкальные",
    "развлекательные и хобби": "Развлекательные и хобби",
    "развлекательные": "Развлекательные и хобби",
    "каналы о моде": "Развлекательные и хобби",
    "хобби": "Развлекательные и хобби",
    "юмор": "Развлекательные и хобби",
    "кулинария": "Развлекательные и хобби",
    "региональные каналы": "Региональные каналы",
    "региональные": "Региональные каналы",
    "местные": "Региональные каналы",
    "international": "Федеральные каналы",
    "религиозные": "Религиозные",
    "религия": "Религиозные",
    "телемагазины": "Телемагазины",
    "магазины": "Телемагазины",
    "радио и веб-камеры": "Радио и веб-камеры",
    "радио": "Радио и веб-камеры",
    "веб-камеры": "Радио и веб-камеры",
    # English (iptv-org)
    "news": "Новости и информация",
    "business": "Новости и информация",
    "legislative": "Новости и информация",
    "weather": "Новости и информация",
    "movies": "Кино и сериалы",
    "series": "Кино и сериалы",
    "classic": "Кино и сериалы",
    "documentary": "Познавательные и наука",
    "science": "Познавательные и наука",
    "education": "Познавательные и наука",
    "culture": "Познавательные и наука",
    "travel": "Познавательные и наука",
    "outdoor": "Познавательные и наука",
    "auto": "Познавательные и наука",
    "history": "Познавательные и наука",
    "kids": "Детские и мультфильмы",
    "animation": "Детские и мультфильмы",
    "sports": "Спортивные",
    "sport": "Спортивные",
    "music": "Музыкальные",
    "entertainment": "Развлекательные и хобби",
    "comedy": "Развлекательные и хобби",
    "cooking": "Развлекательные и хобби",
    "lifestyle": "Развлекательные и хобби",
    "family": "Развлекательные и хобби",
    "relax": "Развлекательные и хобби",
    "religious": "Религиозные",
    "shop": "Телемагазины",
    "shopping": "Телемагазины",
    "radio": "Радио и веб-камеры",
    "webcams": "Радио и веб-камеры",
    "general": "Региональные каналы",
    "undefined": "Региональные каналы",
    "public": "Региональные каналы",
}

CYRILLIC_TRANSLIT: dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


@dataclass
class StreamEntry:
    tvg_id: str
    tvg_name: str
    tvg_logo: str
    group_title: str
    display_name: str
    url: str
    vlc_opts: list[str] = field(default_factory=list)
    kodi_props: list[str] = field(default_factory=list)
    source_id: str = ""
    source_tag: str = ""
    source_priority: int = 10
    canonical_key: str = ""
    score_main: int = 0
    score_jellyfin: int = 0
    geo_blocked: bool = False
    not_24_7: bool = False


# ---------------------------------------------------------------------------
# Minimal YAML loader with PyYAML acceleration + pure-Python fallback
# ---------------------------------------------------------------------------

def _parse_yaml_scalar(raw: str) -> Any:
    val = raw.strip()
    if not val or val in ("null", "Null", "NULL", "~"):
        return None
    if val in ("true", "True", "TRUE"):
        return True
    if val in ("false", "False", "FALSE"):
        return False
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    if re.fullmatch(r"-?\d+\.\d+", val):
        return float(val)
    return val


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx]
    return line


def _simple_yaml_load(text: str) -> Any:
    """Parse straightforward YAML subset (mappings, nested dicts, lists of scalars/dicts)."""
    raw_lines = text.splitlines()
    tokens: list[tuple[int, str]] = []
    for raw in raw_lines:
        cleaned = _strip_yaml_comment(raw).rstrip()
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        tokens.append((indent, cleaned.lstrip(" ")))

    def parse_block(idx: int, min_indent: int) -> tuple[Any, int]:
        if idx >= len(tokens):
            return {}, idx
        indent0, line0 = tokens[idx]
        if line0.startswith("- ") or line0 == "-":
            arr: list[Any] = []
            while idx < len(tokens):
                ind, ln = tokens[idx]
                if ind < min_indent or ind != indent0 or not (ln.startswith("- ") or ln == "-"):
                    break
                rest = ln[2:].strip() if ln.startswith("- ") else ""
                idx += 1
                if not rest:
                    if idx < len(tokens) and tokens[idx][0] > ind:
                        child, idx = parse_block(idx, tokens[idx][0])
                        arr.append(child)
                    else:
                        arr.append(None)
                elif ":" in rest and not (rest.startswith('"') or rest.startswith("'")):
                    k, _, v = rest.partition(":")
                    item: dict[str, Any] = {}
                    k = k.strip()
                    v = v.strip()
                    if v:
                        item[k] = _parse_yaml_scalar(v)
                    elif idx < len(tokens) and tokens[idx][0] > ind + 2:
                        child, idx = parse_block(idx, tokens[idx][0])
                        item[k] = child
                    else:
                        item[k] = None
                    # Consume subsequent keys belonging to this list-item dict
                    while idx < len(tokens) and tokens[idx][0] > ind:
                        sub_ind, sub_ln = tokens[idx]
                        if sub_ln.startswith("- "):
                            break
                        sk, _, sv = sub_ln.partition(":")
                        sk = sk.strip()
                        sv = sv.strip()
                        idx += 1
                        if sv:
                            item[sk] = _parse_yaml_scalar(sv)
                        elif idx < len(tokens) and tokens[idx][0] > sub_ind:
                            child, idx = parse_block(idx, tokens[idx][0])
                            item[sk] = child
                        else:
                            item[sk] = None
                    arr.append(item)
                else:
                    arr.append(_parse_yaml_scalar(rest))
            return arr, idx

        mapping: dict[str, Any] = {}
        while idx < len(tokens):
            ind, ln = tokens[idx]
            if ind < min_indent or ind != indent0 or ln.startswith("- "):
                break
            k, _, v = ln.partition(":")
            k = k.strip()
            v = v.strip()
            idx += 1
            if v:
                mapping[k] = _parse_yaml_scalar(v)
            elif idx < len(tokens) and tokens[idx][0] > ind:
                child, idx = parse_block(idx, tokens[idx][0])
                mapping[k] = child
            else:
                mapping[k] = None
        return mapping, idx

    result, _ = parse_block(0, 0)
    return result


def load_yaml_file(path: str | Path) -> dict[str, Any]:
    text = Path(path).read_text(encoding="utf-8")
    if _pyyaml is not None:
        data = _pyyaml.safe_load(text)
    else:
        data = _simple_yaml_load(text)
    return data if isinstance(data, dict) else {}


# ---------------------------------------------------------------------------
# Parsing & Normalization
# ---------------------------------------------------------------------------

_ATTR_RE = re.compile(r'([a-zA-Z0-9_-]+)="([^"]*)"')
_STATUS_NOT247_RE = re.compile(r"\[(?:Not\s*24/7|Не\s*24/7)\]", re.IGNORECASE)
_STATUS_GEOBLOCK_RE = re.compile(r"\[(?:Geo-?blocked|Заблокирован)\]", re.IGNORECASE)
_RES_PAREN_RE = re.compile(r"\(\s*(?:2160|1080|720|576|540|480|360|240|4K)[pi]?\s*\)", re.IGNORECASE)
_RES_TOKEN_RE = re.compile(r"\b(?:2160p|1080p|1080i|720p|576p|576i|540p|480p|4K|UHD|FHD|Full\s*HD|HD|SD)\b", re.IGNORECASE)
_PLUS_OFFSET_RE = re.compile(r"(?:\(\s*\+(\d)\s*\)|(?<!\d)\+(\d)\b|@Plus(\d)\b)", re.IGNORECASE)
_INT_RE = re.compile(r"(?:\bInternational\b|\bInt\.?(?=\s|$)|\bИнтернационал(?:ьный)?\b|@International\b|-int\b)", re.IGNORECASE)
_REGION_SUFFIX_RE = re.compile(r"@(Belarus|Kazakhstan|Ukraine|Baltic|Europe|Asia|USA|America)\b", re.IGNORECASE)


def sanitize_vlc_opt(line: str) -> str:
    """Strip redundant outer double quotes around #EXTVLCOPT key=value values."""
    s = line.strip()
    if not s.startswith("#EXTVLCOPT:"):
        return s
    prefix = "#EXTVLCOPT:"
    body = s[len(prefix):]
    if "=" not in body:
        return s
    key, value = body.split("=", 1)
    value = value.strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        value = value[1:-1]
    return f"{prefix}{key.strip()}={value}"


def localize_display_tags(name: str) -> str:
    """Translate English iptv-org status tags to Russian."""
    out = re.sub(r"\[Not\s*24/7\]", "[Не 24/7]", name, flags=re.IGNORECASE)
    out = re.sub(r"\[Geo-?blocked\]", "[Заблокирован]", out, flags=re.IGNORECASE)
    out = re.sub(r"\s+", " ", out).strip()
    return out


def extract_clean_tvg_name(raw_name: str) -> str:
    """Extract clean channel name for tvg-name (no resolution/status/source tags)."""
    s = localize_display_tags(raw_name)
    s = _STATUS_NOT247_RE.sub("", s)
    s = _STATUS_GEOBLOCK_RE.sub("", s)
    s = _RES_PAREN_RE.sub("", s)
    s = re.sub(r"\|\s*Auto\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\(\s*(?:Rezerv|Резерв|Orig|Original|Backup)\s*\)", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def extract_variant_marker(tvg_id: str, name: str) -> str:
    """Detect timezone (+2/+4/+7), International, or regional edition markers."""
    combined = f"{tvg_id} {name}"
    m_plus = _PLUS_OFFSET_RE.search(combined)
    if m_plus:
        digit = next(g for g in m_plus.groups() if g is not None)
        return f"plus{digit}"
    if _INT_RE.search(combined):
        return "int"
    m_reg = _REGION_SUFFIX_RE.search(tvg_id)
    if m_reg:
        return m_reg.group(1).lower()
    return ""


def normalize_channel_name(name: str, strip_quality: bool = True) -> str:
    """Produce a normalized comparison key for a Russian/English channel name."""
    s = extract_clean_tvg_name(name)
    # Remove variant suffixes before core normalization (variants handled separately)
    s = _PLUS_OFFSET_RE.sub("", s)
    s = _INT_RE.sub("", s)
    if strip_quality:
        # Only strip trailing/standalone HD/SD/FHD/UHD/4K if something remains
        stripped = _RES_TOKEN_RE.sub("", s)
        if re.sub(r"[\W_]+", "", stripped):
            s = stripped
    s = s.lower().replace("ё", "е")
    # Unify common punctuation/spacing ("АВТО 24" == "Авто24", "ТВ-3" == "ТВ 3")
    s = re.sub(r"[\"'`«»!?.,:;()\[\]/\\+–—\-]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def compact_name_key(name: str) -> str:
    """Space-insensitive normalized name (merges 'Авто24' and 'АВТО 24')."""
    return re.sub(r"\s+", "", normalize_channel_name(name, strip_quality=True))


def is_iptvx_slug(tvg_id: str) -> bool:
    """True when tvg_id looks like a short iptvx.one slug (not iptv-org and not no_epg*)."""
    tid = (tvg_id or "").strip()
    if not tid:
        return False
    low = tid.lower()
    if "@" in tid or ".ru" in low or ".tv" in low or ".ua" in low or ".by" in low or ".kz" in low:
        return False
    if low.startswith("no_epg"):
        return False
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,60}", low))


def extract_picon_slug(logo_url: str) -> str:
    if not logo_url:
        return ""
    m = re.search(r"https?://iptvx\.one/picons/([^/?#]+)\.png", logo_url.strip(), re.IGNORECASE)
    if not m:
        return ""
    slug = m.group(1).strip().lower()
    if slug in BAD_PICON_SLUGS:
        return ""
    return slug


def slugify_identifier(text: str) -> str:
    """Convert any Russian/English channel name into a stable ASCII slug."""
    s = text.lower().strip()
    out: list[str] = []
    for ch in s:
        if ch in CYRILLIC_TRANSLIT:
            out.append(CYRILLIC_TRANSLIT[ch])
        elif ch.isascii() and ch.isalnum():
            out.append(ch)
        else:
            out.append("_")
    slug = re.sub(r"_+", "_", "".join(out)).strip("_")
    return slug or "channel"


def parse_m3u(content: str, source_id: str = "", source_tag: str = "", source_priority: int = 10) -> list[StreamEntry]:
    """Parse M3U text into StreamEntry objects, preserving EXTVLCOPT and KODIPROP."""
    entries: list[StreamEntry] = []
    lines = content.splitlines()
    cur_attrs: dict[str, str] | None = None
    cur_display = ""
    cur_vlc: list[str] = []
    cur_kodi: list[str] = []

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#EXTM3U"):
            continue
        if line.startswith("#EXTINF:"):
            # Reset block state
            cur_vlc = []
            cur_kodi = []
            # Split header vs display name on the last comma outside quotes
            header_part, display_part = _split_extinf(line)
            cur_attrs = {k.lower(): v.strip() for k, v in _ATTR_RE.findall(header_part)}
            cur_display = localize_display_tags(display_part.strip())
            continue
        if line.startswith("#EXTVLCOPT:"):
            if cur_attrs is not None:
                cur_vlc.append(sanitize_vlc_opt(line))
            continue
        if line.startswith("#KODIPROP:"):
            if cur_attrs is not None:
                cur_kodi.append(line)
            continue
        if line.startswith("#"):
            # Other comments/directives like #EXTGRP:
            if line.startswith("#EXTGRP:") and cur_attrs is not None and not cur_attrs.get("group-title"):
                cur_attrs["group-title"] = line[len("#EXTGRP:"):].strip()
            continue

        # Stream URL line
        if cur_attrs is not None:
            url = line
            raw_tvg_name = cur_attrs.get("tvg-name") or cur_display
            clean_name = extract_clean_tvg_name(raw_tvg_name) or extract_clean_tvg_name(cur_display)
            disp = cur_display or clean_name
            geo_blocked = bool(_STATUS_GEOBLOCK_RE.search(disp))
            not_24_7 = bool(_STATUS_NOT247_RE.search(disp))
            entries.append(
                StreamEntry(
                    tvg_id=cur_attrs.get("tvg-id", ""),
                    tvg_name=clean_name,
                    tvg_logo=cur_attrs.get("tvg-logo", ""),
                    group_title=cur_attrs.get("group-title", ""),
                    display_name=disp,
                    url=url,
                    vlc_opts=list(cur_vlc),
                    kodi_props=list(cur_kodi),
                    source_id=source_id,
                    source_tag=source_tag,
                    source_priority=source_priority,
                    geo_blocked=geo_blocked,
                    not_24_7=not_24_7,
                )
            )
            cur_attrs = None
            cur_display = ""
            cur_vlc = []
            cur_kodi = []

    return entries


def _split_extinf(line: str) -> tuple[str, str]:
    in_quotes = False
    comma_idx = -1
    for i, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == "," and not in_quotes:
            comma_idx = i
            break
    if comma_idx == -1:
        return line, ""
    return line[:comma_idx], line[comma_idx + 1:]


# ---------------------------------------------------------------------------
# Group Mapping
# ---------------------------------------------------------------------------

def map_donor_group(raw_group: str, channel_name: str = "") -> str:
    """Map any donor group-title (English or Russian, semicolon-separated) to one of the 12 canonical groups."""
    if raw_group:
        if raw_group in GROUP_INDEX:
            return raw_group
        parts = [p.strip().lower() for p in re.split(r"[;,/|]+", raw_group) if p.strip()]
        # Priority order when donor has multi-tags like "Animation;Kids" or "Comedy;Family;Movies"
        for p in parts:
            if p in DONOR_GROUP_MAP and DONOR_GROUP_MAP[p] != "Региональные каналы":
                return DONOR_GROUP_MAP[p]
        for p in parts:
            if p in DONOR_GROUP_MAP:
                return DONOR_GROUP_MAP[p]

    low_name = (channel_name or "").lower()
    if any(k in low_name for k in ("радио", "radio", "fm", "фм", "веб-камера", "webcam")):
        return "Радио и веб-камеры"
    if any(k in low_name for k in ("магазин", "shop", "ювелирочка", "леомакс", "leomax", "тв-шоп")):
        return "Телемагазины"
    if any(k in low_name for k in ("спас", "союз", "три ангела", "3abn", "вера", "православ")):
        return "Религиозные"
    if any(k in low_name for k in ("спорт", "футбол", "хоккей", "матч!", "бокс", "кхл", "ufc", "sport")):
        return "Спортивные"
    if any(k in low_name for k in ("music", "муз", "хит", "шансон", "mtv", "bridge", "ru.tv", "europaplus")):
        return "Музыкальные"
    if any(k in low_name for k in ("мульт", "детск", "kids", "карусель", "рыжий", "сказки", "смайлик", "уникум")):
        return "Детские и мультфильмы"
    if any(k in low_name for k in ("кино", "сериал", "фильм", "cinema", "movie", "retrovision", "horror", "комедия")):
        return "Кино и сериалы"
    if any(k in low_name for k in ("новост", "news", "рбк", "известия", "тасс", "москва 24", "россия 24", "мир 24")):
        return "Новости и информация"
    if any(k in low_name for k in ("наука", "история", "планета", "природа", "животн", "авто24", "авто 24", "авто плюс", "охота", "рыбалка", "travel", "дискавери", "discovery")):
        return "Познавательные и наука"

    return "Региональные каналы"


# ---------------------------------------------------------------------------
# Blacklist & Strict Filtering
# ---------------------------------------------------------------------------

def is_cyrillic_or_russian(text: str) -> bool:
    return bool(re.search(r"[А-Яа-яЁё]", text or ""))


def check_blacklist(entry: StreamEntry, blacklist: dict[str, Any]) -> str | None:
    """Return rejection reason string if entry must be filtered out, else None."""
    name_low = f"{entry.tvg_name} {entry.display_name}".lower()
    url_low = entry.url.lower()
    group_low = (entry.group_title or "").lower()
    tid_low = (entry.tvg_id or "").strip().lower()

    # Exact blocked tvg-id (e.g. "no_epg")
    for bad_id in blacklist.get("blocked_tvg_ids", []) or []:
        if tid_low and tid_low == str(bad_id).lower():
            return f"blocked_tvg_id:{bad_id}"

    # Blocked groups (18+ / adult / service)
    for bad_grp in blacklist.get("blocked_groups", []) or []:
        bg = str(bad_grp).lower()
        if bg and (group_low == bg or bg in group_low):
            return f"blocked_group:{bad_grp}"

    # Blocked name substrings
    for substr in blacklist.get("blocked_name_substrings", []) or []:
        s = str(substr).lower()
        if s and s in name_low:
            return f"blocked_name:{substr}"

    # Blocked URL substrings
    for substr in blacklist.get("blocked_url_substrings", []) or []:
        s = str(substr).lower()
        if s and s in url_low:
            return f"blocked_url:{substr}"

    # Explicitly mismatched streams (channel_pattern + url_substring)
    for rule in blacklist.get("mismatched_streams", []) or []:
        if not isinstance(rule, dict):
            continue
        pat = str(rule.get("channel_pattern", "")).lower()
        usub = str(rule.get("url_substring", "")).lower()
        if pat and usub and (pat in name_low or pat in tid_low) and usub in url_low:
            return f"mismatched_stream:{pat}+{usub}"

    return None


def passes_strict_source_filter(
    entry: StreamEntry,
    catalog_matched: bool,
    blacklist: dict[str, Any],
) -> bool:
    """For strict sources (like iptv_shared), allow only catalog-known channels,
    Russian-named channels, or allowed cinema halls (e.g. Retrovision)."""
    if catalog_matched:
        return True
    name_low = f"{entry.tvg_name} {entry.display_name}".lower()
    for prefix in blacklist.get("strict_source_allowed_cinema_prefixes", []) or []:
        if str(prefix).lower() in name_low:
            return True
    if is_cyrillic_or_russian(entry.tvg_name) or is_cyrillic_or_russian(entry.display_name):
        return True
    return False


# ---------------------------------------------------------------------------
# URL Normalization, Deduplication & Safe/Probe Validation
# ---------------------------------------------------------------------------

def normalize_url_key(url: str) -> str:
    """Normalize scheme (http/https) and host casing while preserving significant query params."""
    parsed = urllib.parse.urlsplit(url.strip())
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if (parsed.scheme == "http" and port == 80) or (parsed.scheme == "https" and port == 443):
        port = None
    netloc = f"{host}:{port}" if port else host
    path = parsed.path or "/"
    # Preserve exact query parameters (sorted only? No, keep original order/values to be safe on tokens)
    query = parsed.query
    return f"{netloc}{path}?{query}" if query else f"{netloc}{path}"


def is_valid_url_syntax(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(url.strip())
        if parsed.scheme.lower() not in ("http", "https"):
            return False
        if not parsed.hostname or "." not in parsed.hostname:
            return False
        return True
    except ValueError:
        return False


def is_expired_signed_url(url: str, now_ts: float | None = None) -> bool:
    """Detect expired signed URLs such as bl.rutube.ru?e=<unix_ts> or /p/<sig>,<unix_ts>/."""
    now = time.time() if now_ts is None else now_ts
    try:
        parsed = urllib.parse.urlsplit(url)
        params = urllib.parse.parse_qs(parsed.query)
    except ValueError:
        return False

    for key in ("e", "exp", "expires", "expire"):
        vals = params.get(key)
        if not vals:
            continue
        raw = vals[0].strip()
        if re.fullmatch(r"\d{9,11}", raw):
            ts = int(raw)
            # Only treat realistic unix timestamps (year 2001 .. 2100) as expiration times
            if 1_000_000_000 <= ts <= 4_102_444_800 and ts < int(now):
                return True

    # Also detect path-embedded signature expiration like /p/<token>,<unix_ts>/
    for m in re.finditer(r",(\d{10})(?:/|$)", parsed.path):
        ts = int(m.group(1))
        if 1_500_000_000 <= ts <= 4_102_444_800 and ts < int(now):
            return True
    return False


def is_raw_ipv4(host: str) -> bool:
    return bool(re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", host or ""))


def check_dns_hosts(urls: list[str], max_workers: int = 24) -> set[str]:
    """Return set of hostnames that definitively returned DNS NXDOMAIN (EAI_NONAME).

    Transient DNS errors / timeouts are NOT treated as dead to avoid false positives.
    """
    hosts = set()
    for u in urls:
        try:
            h = (urllib.parse.urlsplit(u).hostname or "").lower()
            if h and not is_raw_ipv4(h):
                hosts.add(h)
        except ValueError:
            continue

    nxdomain_hosts: set[str] = set()

    def _resolve(host: str) -> tuple[str, bool]:
        try:
            socket.getaddrinfo(host, 80, type=socket.SOCK_STREAM)
            return host, False
        except socket.gaierror as exc:
            # EAI_NONAME (-2 on Linux) = definitive NXDOMAIN
            if exc.errno == socket.EAI_NONAME:
                return host, True
            return host, False
        except Exception:
            return host, False

    if not hosts:
        return nxdomain_hosts

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(max_workers, len(hosts))) as pool:
        for host, is_nx in pool.map(_resolve, hosts):
            if is_nx:
                nxdomain_hosts.add(host)
    return nxdomain_hosts


def probe_stream_urls(urls: list[str], timeout: float = 6.0, max_workers: int = 20) -> set[str]:
    """Optional active HTTP HEAD/GET probe (--check-mode probe). Returns set of dead URLs."""
    dead: set[str] = set()

    def _probe(url: str) -> tuple[str, bool]:
        headers = {"User-Agent": "Mozilla/5.0 (IPTV-RU-merged Validator)"}
        for method in ("HEAD", "GET"):
            try:
                req = urllib.request.Request(url, headers=headers, method=method)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    code = getattr(resp, "status", 200)
                    if 200 <= code < 400:
                        return url, False
                    if code in (404, 410):
                        return url, True
            except urllib.error.HTTPError as exc:
                if exc.code in (405, 403) and method == "HEAD":
                    continue
                if exc.code in (404, 410):
                    return url, True
                # 403 could be geo-block or UA check; only fail on 404/410/5xx
                if exc.code >= 500:
                    return url, True
                return url, False
            except Exception:
                return url, True
        return url, False

    unique_urls = list(dict.fromkeys(urls))
    if not unique_urls:
        return dead

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(max_workers, len(unique_urls))) as pool:
        for url, is_dead in pool.map(_probe, unique_urls):
            if is_dead:
                dead.add(url)
    return dead


# ---------------------------------------------------------------------------
# Stream Scoring
# ---------------------------------------------------------------------------

def score_stream(entry: StreamEntry, jellyfin_mode: bool = False) -> int:
    """Compute stream quality score according to project rules."""
    score = 0
    combined = f"{entry.display_name} {entry.tvg_name} {entry.url}".lower()

    # Resolution score
    if re.search(r"(?:2160p|\b4k\b|\buhd\b)", combined):
        score += 40
    elif re.search(r"(?:1080[pi]|\bfhd\b|\bhd\b|_hd\b|-hd\b)", combined):
        score += 30
    elif re.search(r"(?:720p)", combined):
        score += 20
    elif re.search(r"(?:576[pi]|540p|480p|\bsd\b)", combined):
        score += 10

    # Protocol & scheme score
    parsed = urllib.parse.urlsplit(entry.url)
    path_low = parsed.path.lower()
    if ".m3u8" in path_low or "m3u8" in parsed.query.lower():
        score += 20
    elif ".mpd" in path_low:
        score -= 30
    else:
        score += 0

    if parsed.scheme.lower() == "https":
        score += 5

    # Availability tags
    if not entry.geo_blocked:
        score += 25
    if not entry.not_24_7:
        score += 10

    # VLC custom headers penalty/bonus (especially important for Jellyfin)
    has_finicky_opts = any(
        opt.lower().startswith("#extvlcopt:http-user-agent=")
        or opt.lower().startswith("#extvlcopt:http-referrer=")
        for opt in entry.vlc_opts
    )
    if not has_finicky_opts:
        score += 15 if jellyfin_mode else 5

    # Trusted CDN vs raw IPv4
    host = (parsed.hostname or "").lower()
    if any(host == d or host.endswith(f".{d}") for d in TRUSTED_CDN_DOMAINS):
        score += 20
    elif is_raw_ipv4(host):
        score -= 10

    # Small source priority tie-breaker (priority 0 > 1 > 2 > 3)
    score += max(0, 4 - entry.source_priority) * 2
    return score


# ---------------------------------------------------------------------------
# Sorting (digits/Latin first, then Cyrillic)
# ---------------------------------------------------------------------------

def channel_sort_key(tvg_name: str) -> tuple[int, str]:
    """Sort digits & Latin before Cyrillic, case-insensitively."""
    s = (tvg_name or "").strip()
    if not s:
        return (2, "")
    first = s[0]
    if re.match(r"[А-Яа-яЁё]", first):
        bucket = 1
    else:
        bucket = 0
    return (bucket, s.lower().replace("ё", "е"))


# ---------------------------------------------------------------------------
# Catalog Lookup & Resolution
# ---------------------------------------------------------------------------

class ChannelCatalog:
    """In-memory index over config/channel_catalog.json."""

    def __init__(self, data: dict[str, Any]):
        self.raw = data
        self.channels: dict[str, dict[str, Any]] = data.get("channels", {})
        self.by_tvg_id: dict[str, str] = {}
        self.by_name_variant: dict[tuple[str, str], str] = {}
        self.by_compact_variant: dict[tuple[str, str], str] = {}

        for key, rec in self.channels.items():
            variant = rec.get("variant", "")
            for tid in rec.get("tvg_id_aliases", []):
                if tid:
                    self.by_tvg_id[tid.lower()] = key
            canon_id = rec.get("tvg_id", "")
            if canon_id and not canon_id.lower().startswith("no_epg"):
                self.by_tvg_id[canon_id.lower()] = key
            for alias in rec.get("name_aliases", []):
                norm = normalize_channel_name(alias, strip_quality=True)
                comp = compact_name_key(alias)
                if norm:
                    self.by_name_variant[(norm, variant)] = key
                if comp:
                    self.by_compact_variant[(comp, variant)] = key
            canon_name = rec.get("tvg_name", "")
            if canon_name:
                norm = normalize_channel_name(canon_name, strip_quality=True)
                comp = compact_name_key(canon_name)
                if norm:
                    self.by_name_variant.setdefault((norm, variant), key)
                if comp:
                    self.by_compact_variant.setdefault((comp, variant), key)

    @classmethod
    def load(cls, path: str | Path) -> "ChannelCatalog":
        p = Path(path)
        if not p.exists():
            return cls({"version": 1, "channels": {}})
        return cls(json.loads(p.read_text(encoding="utf-8")))

    def lookup(self, entry: StreamEntry) -> tuple[str | None, dict[str, Any] | None]:
        variant = extract_variant_marker(entry.tvg_id, f"{entry.tvg_name} {entry.display_name}")
        tid_low = (entry.tvg_id or "").strip().lower()

        # 1. Exact tvg-id alias match (except shared placeholder like no_epg_cinema)
        if tid_low and not tid_low.startswith("no_epg") and tid_low in self.by_tvg_id:
            key = self.by_tvg_id[tid_low]
            rec = self.channels[key]
            # Respect variant isolation (+2/+4/+7/International must not collapse into base MSK channel)
            if rec.get("variant", "") == variant:
                return key, rec

        # 2. Normalized name + variant match
        norm = normalize_channel_name(entry.tvg_name or entry.display_name, strip_quality=True)
        if norm and (norm, variant) in self.by_name_variant:
            key = self.by_name_variant[(norm, variant)]
            return key, self.channels[key]

        # 3. Compact (space-insensitive) name + variant match (handles "АВТО 24" vs "Авто24")
        comp = compact_name_key(entry.tvg_name or entry.display_name)
        if comp and (comp, variant) in self.by_compact_variant:
            key = self.by_compact_variant[(comp, variant)]
            return key, self.channels[key]

        return None, None


# ---------------------------------------------------------------------------
# HTTP Downloader with Retries
# ---------------------------------------------------------------------------

def fetch_url_text(url: str, timeout: int = 20, retries: int = 3) -> tuple[str | None, str | None]:
    """Download URL text with retries and timeout. Returns (content, error_message)."""
    headers = {"User-Agent": "IPTV-RU-merged/1.0 (+https://github.com/CATIOR/IPTV-RU-merged)"}
    last_error = "unknown error"

    for attempt in range(1, max(1, retries) + 1):
        try:
            if _requests is not None:
                resp = _requests.get(url, headers=headers, timeout=timeout)
                if resp.status_code == 200:
                    resp.encoding = resp.encoding or "utf-8"
                    return resp.text, None
                last_error = f"HTTP {resp.status_code}"
                if 400 <= resp.status_code < 500 and resp.status_code != 429:
                    break
            else:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read()
                    return raw.decode("utf-8", errors="replace"), None
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code}"
            if 400 <= exc.code < 500 and exc.code != 429:
                break
        except Exception as exc:
            last_error = str(exc)

        if attempt < retries:
            time.sleep(min(2 * attempt, 5))

    return None, last_error


# ---------------------------------------------------------------------------
# Playlist Rendering
# ---------------------------------------------------------------------------

def _escape_attr(val: str) -> str:
    return (val or "").replace('"', "'").replace("\n", " ").replace("\r", " ").strip()


def format_epg_header(epg_cfg: dict[str, Any]) -> str:
    urls = []
    primary = (epg_cfg or {}).get("primary", "https://iptvx.one/epg/epg.xml.gz")
    fallback = (epg_cfg or {}).get("fallback", "")
    if primary:
        urls.append(primary)
    if fallback and fallback != primary:
        urls.append(fallback)
    return f'#EXTM3U url-tvg="{",".join(urls)}"'


def render_main_playlist(
    grouped_channels: list[tuple[str, list[StreamEntry]]],
    epg_cfg: dict[str, Any],
    max_mirrors: int = 3,
) -> tuple[str, dict[str, Any]]:
    """Render merged_final_perfect.m3u with up to max_mirrors streams per channel."""
    lines = [format_epg_header(epg_cfg)]
    group_counts: dict[str, int] = {g: 0 for g in GROUP_ORDER}
    group_unique_channels: dict[str, int] = {g: 0 for g in GROUP_ORDER}
    total_streams = 0
    total_channels = 0

    for group_title, channel_groups in grouped_channels:
        # channel_groups is actually list of StreamEntry belonging to a single channel;
        # caller passes list of (group_title, [streams_for_channel])
        if not channel_groups:
            continue
        selected = channel_groups[:max_mirrors]
        total_channels += 1
        group_unique_channels[group_title] = group_unique_channels.get(group_title, 0) + 1
        for entry in selected:
            extinf = (
                f'#EXTINF:-1 tvg-id="{_escape_attr(entry.tvg_id)}" '
                f'tvg-name="{_escape_attr(entry.tvg_name)}" '
                f'tvg-logo="{_escape_attr(entry.tvg_logo)}" '
                f'group-title="{_escape_attr(entry.group_title)}",'
                f'{entry.display_name}'
            )
            lines.append(extinf)
            for opt in entry.vlc_opts:
                lines.append(sanitize_vlc_opt(opt))
            for kodi in entry.kodi_props:
                lines.append(kodi)
            lines.append(entry.url)
            total_streams += 1
            group_counts[group_title] = group_counts.get(group_title, 0) + 1

    text = "\n".join(lines) + "\n"
    meta = {
        "total_streams": total_streams,
        "unique_channels": total_channels,
        "groups_streams": group_counts,
        "groups_channels": group_unique_channels,
    }
    return text, meta


def _pick_best_jellyfin_stream(streams: list[StreamEntry]) -> StreamEntry | None:
    """Pick the single best stream for Jellyfin:
    - Exclude [Заблокирован]
    - Exclude .mpd if any non-.mpd alternative exists
    - Rank by score_jellyfin (which rewards absence of EXTVLCOPT user-agent/referrer)
    """
    non_geo = [s for s in streams if not s.geo_blocked]
    if not non_geo:
        return None
    non_mpd = [s for s in non_geo if ".mpd" not in urllib.parse.urlsplit(s.url).path.lower()]
    pool = non_mpd if non_mpd else non_geo
    pool_sorted = sorted(pool, key=lambda s: (-s.score_jellyfin, -s.score_main, s.source_priority, s.url))
    return pool_sorted[0]


def make_unique_jellyfin_tvg_id(entry: StreamEntry, used_ids: set[str]) -> str:
    """Guarantee globally unique, stable tvg-id across merged_jellyfin.m3u."""
    base_id = (entry.tvg_id or "").strip()
    if not base_id or base_id.lower().startswith("no_epg"):
        candidate = f"no_epg_{slugify_identifier(entry.tvg_name or entry.display_name)}"
    else:
        candidate = base_id

    if candidate.lower() not in used_ids:
        used_ids.add(candidate.lower())
        return candidate

    # Collision fallback: append deterministic slug of tvg_name or counter
    name_slug = slugify_identifier(entry.tvg_name or entry.display_name)
    alt = f"{candidate}_{name_slug}"
    if alt.lower() not in used_ids:
        used_ids.add(alt.lower())
        return alt

    idx = 2
    while f"{candidate}_{idx}".lower() in used_ids:
        idx += 1
    final_id = f"{candidate}_{idx}"
    used_ids.add(final_id.lower())
    return final_id


def render_jellyfin_playlist(
    grouped_channels: list[tuple[str, list[StreamEntry]]],
    epg_cfg: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    """Render merged_jellyfin.m3u: 1 best stream per channel, unique tvg-id, sequential tvg-chno."""
    lines = [format_epg_header(epg_cfg)]
    group_counts: dict[str, int] = {g: 0 for g in GROUP_ORDER}
    used_ids: set[str] = set()
    chno = 0

    for group_title, streams in grouped_channels:
        best = _pick_best_jellyfin_stream(streams)
        if best is None:
            continue
        chno += 1
        unique_id = make_unique_jellyfin_tvg_id(best, used_ids)
        # Clean display name in Jellyfin (strip status tags if any remain)
        display_name = best.tvg_name or extract_clean_tvg_name(best.display_name)
        extinf = (
            f'#EXTINF:-1 tvg-chno="{chno}" '
            f'tvg-id="{_escape_attr(unique_id)}" '
            f'tvg-name="{_escape_attr(best.tvg_name)}" '
            f'tvg-logo="{_escape_attr(best.tvg_logo)}" '
            f'group-title="{_escape_attr(best.group_title)}",'
            f'{display_name}'
        )
        lines.append(extinf)
        # Only emit VLC options if present on chosen stream (we already preferred streams without them)
        for opt in best.vlc_opts:
            lines.append(sanitize_vlc_opt(opt))
        lines.append(best.url)
        group_counts[group_title] = group_counts.get(group_title, 0) + 1

    text = "\n".join(lines) + "\n"
    meta = {
        "total_channels": chno,
        "groups_channels": group_counts,
    }
    return text, meta


def clone_entry(entry: StreamEntry) -> StreamEntry:
    return copy.deepcopy(entry)
