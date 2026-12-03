#!/usr/bin/env python3
"""One-time bootstrap script to extract config/channel_catalog.json from merged_final_perfect.m3u.

Applies required catalog bugfixes immediately:
- Horror TV: replaces erroneous hustler-tv.png logo with neutral empty logo.
- РЕН ТВ (rentv): replaces erroneous 18.png / rentv-int.png logo with https://iptvx.one/picons/rentv.png.
- Авто24 / АВТО 24 and Домашние животные: unified strictly into 'Познавательные и наука'
  (eliminating cross-group duplication in 'Развлекательные и хобби').
- Separates +2/+4/+7 and International variants from base Moscow channels.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from iptv_lib import (
    CATALOG_BUGFIX_OVERRIDES,
    GROUP_INDEX,
    IPTVX_PICON_PREFIX,
    StreamEntry,
    check_blacklist,
    compact_name_key,
    extract_picon_slug,
    extract_variant_marker,
    is_iptvx_slug,
    load_yaml_file,
    map_donor_group,
    normalize_channel_name,
    parse_m3u,
    slugify_identifier,
)


def _choose_canonical_name(entries: list[StreamEntry], variant: str) -> str:
    """Pick cleanest human-readable tvg_name for a channel bucket."""
    candidates: list[str] = []
    for e in entries:
        nm = (e.tvg_name or "").strip()
        if nm:
            candidates.append(nm)
    if not candidates:
        return "Unknown"

    # Prefer mixed-case Cyrillic/Latin name without trailing HD/SD over ALL CAPS
    def _rank(name: str) -> tuple[int, int, int, str]:
        is_all_caps = 1 if (len(name) > 4 and name.isupper()) else 0
        has_hd = 1 if name.upper().endswith(" HD") else 0
        # Prefer standard title casing; shorter clean names preferred
        return (is_all_caps, has_hd, len(name), name)

    best = sorted(candidates, key=_rank)[0]
    # Remove redundant trailing HD if a non-HD sibling exists
    if best.upper().endswith(" HD"):
        base = best[:-3].strip()
        if base:
            best = base

    # Ensure timezone/International variant is clearly visible in tvg_name
    if variant.startswith("plus") and f"+{variant[4:]}" not in best:
        best = f"{best} (+{variant[4:]})"
    elif variant == "int" and "int" not in best.lower():
        best = f"{best} International"
    elif variant in ("belarus", "kazakhstan") and variant not in best.lower():
        best = f"{best} ({variant.title()})"
    return best


def _choose_canonical_group(entries: list[StreamEntry], canonical_name: str) -> str:
    counts: Counter[str] = Counter()
    for e in entries:
        grp = map_donor_group(e.group_title, canonical_name)
        counts[grp] += 1
    if not counts:
        return "Региональные каналы"
    # Prefer the most frequent group, tie-broken by GROUP_ORDER
    return sorted(counts.keys(), key=lambda g: (-counts[g], GROUP_INDEX.get(g, 99)))[0]


def build_catalog_from_m3u(
    m3u_path: Path,
    blacklist_path: Path,
) -> dict[str, Any]:
    content = m3u_path.read_text(encoding="utf-8")
    blacklist = load_yaml_file(blacklist_path) if blacklist_path.exists() else {}
    entries = parse_m3u(content, source_id="bootstrap_reference")

    # Filter out obvious garbage/18+ stubs while keeping channel entries even if one mirror is mismatched
    # (for mismatched streams like Мир Сериала + ctc_kids, the channel metadata itself is still valid!).
    buckets: dict[tuple[str, str], list[StreamEntry]] = defaultdict(list)
    skipped_stub_count = 0

    for entry in entries:
        reason = check_blacklist(entry, blacklist)
        if reason and not reason.startswith("mismatched_stream:"):
            skipped_stub_count += 1
            continue
        variant = extract_variant_marker(entry.tvg_id, f"{entry.tvg_name} {entry.display_name}")
        comp = compact_name_key(entry.tvg_name or entry.display_name)
        if not comp:
            continue
        buckets[(comp, variant)].append(entry)

    # First pass: collect explicitly claimed iptvx.one slugs so picon inference never steals them
    claimed_slugs: set[str] = set()
    for (_, _), group_entries in buckets.items():
        for e in group_entries:
            if is_iptvx_slug(e.tvg_id):
                claimed_slugs.add(e.tvg_id.strip().lower())

    channels: dict[str, dict[str, Any]] = {}
    used_keys: set[str] = set()

    for (comp, variant), group_entries in sorted(buckets.items()):
        canon_name = _choose_canonical_name(group_entries, variant)
        canon_group = _choose_canonical_group(group_entries, canon_name)

        # Collect all tvg-id and name aliases
        tvg_id_aliases = sorted({e.tvg_id.strip() for e in group_entries if e.tvg_id.strip()})
        name_aliases = sorted(
            {
                e.tvg_name.strip()
                for e in group_entries
                if e.tvg_name.strip()
            }
            | {
                normalize_channel_name(e.tvg_name or e.display_name, strip_quality=True)
                for e in group_entries
                if (e.tvg_name or e.display_name).strip()
            }
        )

        # Determine canonical tvg_id (priority: short iptvx.one slug)
        iptvx_ids = [tid for tid in tvg_id_aliases if is_iptvx_slug(tid)]
        picon_slugs = [extract_picon_slug(e.tvg_logo) for e in group_entries]
        picon_slugs = [s for s in picon_slugs if s]

        canon_tvg_id = ""
        if iptvx_ids:
            # Prefer non-int slug for base channel, -int slug for int variant
            if variant == "int":
                int_slugs = [s for s in iptvx_ids if s.endswith("-int")]
                canon_tvg_id = int_slugs[0] if int_slugs else iptvx_ids[0]
            else:
                non_int_slugs = [s for s in iptvx_ids if not s.endswith("-int")]
                canon_tvg_id = non_int_slugs[0] if non_int_slugs else iptvx_ids[0]
        elif not variant and picon_slugs:
            # Infer iptvx.one slug from picon ONLY for base channels and when unclaimed & non-int
            candidate = Counter(picon_slugs).most_common(1)[0][0]
            if (
                candidate
                and not candidate.endswith("-int")
                and candidate not in claimed_slugs
                and candidate not in used_keys
            ):
                # Guard against derived channels stealing base picon (e.g. "Звезда Плюс" having zvezda.png)
                if "плюс" not in canon_name.lower() and "plus" not in canon_name.lower():
                    canon_tvg_id = candidate
                    claimed_slugs.add(candidate)

        if not canon_tvg_id:
            # Handle no_epg_cinema channels uniquely by generating stable slug
            if all(tid.lower().startswith("no_epg") for tid in tvg_id_aliases) and tvg_id_aliases:
                canon_tvg_id = f"no_epg_{slugify_identifier(canon_name)}"
            elif tvg_id_aliases:
                # Prefer @SD or @HD iptv-org ID
                sd_ids = [t for t in tvg_id_aliases if "@SD" in t or "@HD" in t]
                canon_tvg_id = sd_ids[0] if sd_ids else tvg_id_aliases[0]
            else:
                canon_tvg_id = f"no_epg_{slugify_identifier(canon_name)}"

        # Determine canonical logo (priority: valid https://iptvx.one/picons/<slug>.png)
        canon_logo = ""
        if is_iptvx_slug(canon_tvg_id) and canon_tvg_id.lower() not in ("horrortv",):
            # Prefer matching iptvx picon if present in entries or if canon_tvg_id is a known iptvx slug
            matching_picon = f"{IPTVX_PICON_PREFIX}{canon_tvg_id.lower()}.png"
            entry_iptvx_logos = [
                e.tvg_logo.strip()
                for e in group_entries
                if e.tvg_logo.strip().startswith(IPTVX_PICON_PREFIX)
                and extract_picon_slug(e.tvg_logo)
            ]
            if matching_picon in entry_iptvx_logos:
                canon_logo = matching_picon
            elif entry_iptvx_logos:
                # Avoid assigning -int logo to non-int channel
                if variant != "int":
                    non_int_logos = [l for l in entry_iptvx_logos if not l.endswith("-int.png")]
                    canon_logo = non_int_logos[0] if non_int_logos else matching_picon
                else:
                    canon_logo = entry_iptvx_logos[0]
            else:
                canon_logo = matching_picon
        else:
            valid_logos = [
                e.tvg_logo.strip()
                for e in group_entries
                if e.tvg_logo.strip()
                and "hustler-tv.png" not in e.tvg_logo.lower()
                and "/picons/18.png" not in e.tvg_logo.lower()
            ]
            iptvx_logos = [l for l in valid_logos if l.startswith(IPTVX_PICON_PREFIX)]
            if iptvx_logos:
                canon_logo = iptvx_logos[0]
            elif valid_logos:
                canon_logo = valid_logos[0]

        # Build stable catalog key
        key = canon_tvg_id.lower()
        if variant and not key.endswith(variant) and not key.endswith(f"-{variant}") and f"@{variant}" not in key:
            key = f"{key}__{variant}"
        if key in used_keys:
            key = f"{slugify_identifier(canon_name)}__{variant}" if variant else slugify_identifier(canon_name)
        while key in used_keys:
            key = f"{key}_alt"
        used_keys.add(key)

        record: dict[str, Any] = {
            "tvg_id": canon_tvg_id,
            "tvg_name": canon_name,
            "tvg_logo": canon_logo,
            "group_title": canon_group,
            "variant": variant,
            "tvg_id_aliases": tvg_id_aliases,
            "name_aliases": name_aliases,
        }

        # Apply mandatory bugfix overrides
        override_key = canon_tvg_id.lower()
        if override_key in CATALOG_BUGFIX_OVERRIDES:
            override = CATALOG_BUGFIX_OVERRIDES[override_key]
            record["tvg_id"] = override["tvg_id"]
            record["tvg_name"] = override["tvg_name"]
            record["tvg_logo"] = override["tvg_logo"]
            record["group_title"] = override["group_title"]

        channels[key] = record

    # Final defensive check for cross-group bugfixes by normalized name
    for key, rec in channels.items():
        comp_nm = compact_name_key(rec["tvg_name"])
        if comp_nm == "авто24":
            rec.update(CATALOG_BUGFIX_OVERRIDES["avto24"])
        elif comp_nm == "домашниеживотные":
            rec.update(CATALOG_BUGFIX_OVERRIDES["domashnie-zhivotnye"])
        elif comp_nm == "horrortv":
            rec.update(CATALOG_BUGFIX_OVERRIDES["horrortv"])
        elif comp_nm == "рентв" and rec.get("variant", "") == "":
            rec.update(CATALOG_BUGFIX_OVERRIDES["rentv"])
        elif comp_nm == "рентв" and rec.get("variant", "") == "int":
            rec.update(CATALOG_BUGFIX_OVERRIDES["rentv-int"])

    return {
        "version": 1,
        "description": "Canonical Russian IPTV channel catalog extracted from reference merged_final_perfect.m3u",
        "total_channels": len(channels),
        "skipped_stub_entries": skipped_stub_count,
        "channels": dict(sorted(channels.items(), key=lambda kv: kv[0])),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Bootstrap config/channel_catalog.json from reference M3U.")
    parser.add_argument(
        "--input",
        default=str(REPO_ROOT / "merged_final_perfect.m3u"),
        help="Path to reference M3U file (default: merged_final_perfect.m3u)",
    )
    parser.add_argument(
        "--blacklist",
        default=str(REPO_ROOT / "config" / "blacklist.yaml"),
        help="Path to blacklist.yaml",
    )
    parser.add_argument(
        "--output",
        default=str(REPO_ROOT / "config" / "channel_catalog.json"),
        help="Output path for channel_catalog.json",
    )
    args = parser.parse_args()

    in_path = Path(args.input)
    if not in_path.exists():
        print(f"[ERROR] Reference M3U not found: {in_path}", file=sys.stderr)
        return 1

    catalog = build_catalog_from_m3u(in_path, Path(args.blacklist))
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(
        f"[OK] Bootstrapped {catalog['total_channels']} canonical channels "
        f"(skipped {catalog['skipped_stub_entries']} stub entries) -> {out_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
