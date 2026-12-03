#!/usr/bin/env python3
"""Core IPTV merge pipeline for CATIOR/IPTV-RU-merged.

Fetches configured M3U sources, filters garbage/mismatched/expired streams,
normalizes metadata against config/channel_catalog.json, deduplicates and scores
mirrors, and atomically generates:
  - merged_final_perfect.m3u  (up to N=3 mirrors per channel, full EXTVLCOPT)
  - merged_jellyfin.m3u       (1 best stream per channel, unique tvg-id, tvg-chno)
  - docs/stats.json & public/stats.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import tempfile
import urllib.parse
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from iptv_lib import (
    GROUP_INDEX,
    GROUP_ORDER,
    IPTVX_PICON_PREFIX,
    ChannelCatalog,
    StreamEntry,
    channel_sort_key,
    check_blacklist,
    check_dns_hosts,
    compact_name_key,
    extract_clean_tvg_name,
    extract_picon_slug,
    extract_variant_marker,
    fetch_url_text,
    is_expired_signed_url,
    is_iptvx_slug,
    is_valid_url_syntax,
    load_yaml_file,
    localize_display_tags,
    map_donor_group,
    normalize_channel_name,
    normalize_url_key,
    parse_m3u,
    passes_strict_source_filter,
    probe_stream_urls,
    render_jellyfin_playlist,
    render_main_playlist,
    score_stream,
    slugify_identifier,
)


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _build_display_name(canonical_tvg_name: str, raw_display: str) -> str:
    """Keep canonical channel name while preserving quality/status tags like HD (1080p) [Не 24/7]."""
    raw = localize_display_tags(raw_display or canonical_tvg_name)
    # Extract trailing parenthetical resolution and bracketed status tags from raw display
    import re

    tags: list[str] = []
    # Keep HD / 4K indicator if present in raw display and not already in canonical name
    if re.search(r"\b4K\b", raw, re.IGNORECASE) and "4k" not in canonical_tvg_name.lower():
        tags.append("4K")
    elif re.search(r"\bHD\b", raw, re.IGNORECASE) and "hd" not in canonical_tvg_name.lower():
        tags.append("HD")

    for m in re.finditer(r"\(\s*(?:2160|1080|720|576|540|480|360|240|4K)[pi]?\s*\)", raw, re.IGNORECASE):
        token = m.group(0).strip()
        if token not in tags and token not in canonical_tvg_name:
            tags.append(token)

    for m in re.finditer(r"\[(?:Не\s*24/7|Заблокирован)\]", raw):
        token = m.group(0).strip()
        if token not in tags:
            tags.append(token)

    if not tags:
        return canonical_tvg_name
    return f"{canonical_tvg_name} {' '.join(tags)}"


def resolve_and_normalize_entries(
    raw_entries: list[StreamEntry],
    catalog: ChannelCatalog,
    blacklist: dict[str, Any],
    strict_source_ids: set[str],
) -> tuple[list[StreamEntry], Counter[str]]:
    """Apply blacklist, strict source filtering, smolnp slug learning, and catalog normalization."""
    drop_counts: Counter[str] = Counter()

    # Pass 1: learn dynamic iptvx.one slugs from high-priority smolnp/local entries
    dynamic_slug_by_comp: dict[tuple[str, str], tuple[str, str]] = {}
    for e in raw_entries:
        if e.source_priority <= 1 and is_iptvx_slug(e.tvg_id):
            variant = extract_variant_marker(e.tvg_id, f"{e.tvg_name} {e.display_name}")
            comp = compact_name_key(e.tvg_name or e.display_name)
            if comp and (comp, variant) not in dynamic_slug_by_comp:
                logo = e.tvg_logo if extract_picon_slug(e.tvg_logo) else f"{IPTVX_PICON_PREFIX}{e.tvg_id.lower()}.png"
                dynamic_slug_by_comp[(comp, variant)] = (e.tvg_id.strip(), logo)

    normalized: list[StreamEntry] = []

    for entry in raw_entries:
        # Basic URL syntax validation
        if not is_valid_url_syntax(entry.url):
            drop_counts["invalid_url"] += 1
            continue

        # Blacklist checks (mismatched streams, ads, 18+, .mp4, no_epg)
        bad_reason = check_blacklist(entry, blacklist)
        if bad_reason:
            bucket = bad_reason.split(":", 1)[0]
            drop_counts[bucket] += 1
            continue

        cat_key, cat_rec = catalog.lookup(entry)
        catalog_matched = cat_rec is not None

        # Strict donor filter (e.g., iptv_shared)
        if entry.source_id in strict_source_ids and not passes_strict_source_filter(
            entry, catalog_matched, blacklist
        ):
            drop_counts["strict_source_filtered"] += 1
            continue

        variant = extract_variant_marker(entry.tvg_id, f"{entry.tvg_name} {entry.display_name}")

        if cat_rec is not None:
            canon_id = cat_rec["tvg_id"]
            canon_name = cat_rec["tvg_name"]
            canon_group = cat_rec["group_title"]
            canon_logo = cat_rec.get("tvg_logo", "")
            # If catalog intentionally emptied logo (e.g. Horror TV), keep it empty;
            # otherwise fall back to donor logo only if donor logo is safe
            if not canon_logo and canon_id.lower() != "horrortv":
                donor_logo = entry.tvg_logo.strip()
                if donor_logo and "hustler-tv.png" not in donor_logo.lower() and "/picons/18.png" not in donor_logo.lower():
                    canon_logo = donor_logo
            canon_key = cat_key or canon_id.lower()
        else:
            # Not in catalog: normalize dynamically & check smolnp learned slugs
            clean_name = extract_clean_tvg_name(entry.tvg_name or entry.display_name)
            if variant.startswith("plus") and f"+{variant[4:]}" not in clean_name:
                clean_name = f"{clean_name} (+{variant[4:]})"
            elif variant == "int" and "int" not in clean_name.lower():
                clean_name = f"{clean_name} International"
            elif variant in ("belarus", "kazakhstan") and variant not in clean_name.lower():
                clean_name = f"{clean_name} ({variant.title()})"

            comp = compact_name_key(clean_name)
            dyn = dynamic_slug_by_comp.get((comp, variant))
            if dyn:
                canon_id, canon_logo = dyn
            else:
                canon_id = entry.tvg_id.strip() or f"no_epg_{slugify_identifier(clean_name)}"
                donor_logo = entry.tvg_logo.strip()
                if "hustler-tv.png" in donor_logo.lower() or "/picons/18.png" in donor_logo.lower():
                    canon_logo = ""
                elif is_iptvx_slug(canon_id):
                    canon_logo = donor_logo if extract_picon_slug(donor_logo) else f"{IPTVX_PICON_PREFIX}{canon_id.lower()}.png"
                else:
                    canon_logo = donor_logo

            canon_name = clean_name
            canon_group = map_donor_group(entry.group_title, canon_name)
            canon_key = f"{comp}__{variant}" if variant else (comp or slugify_identifier(canon_name))

        # Keep clean display name with resolution/status tags
        display_name = _build_display_name(canon_name, entry.display_name)

        entry.tvg_id = canon_id
        entry.tvg_name = canon_name
        entry.tvg_logo = canon_logo
        entry.group_title = canon_group if canon_group in GROUP_INDEX else "Региональные каналы"
        entry.display_name = display_name
        entry.canonical_key = canon_key

        # Re-check blacklist after catalog normalization (catches English donor names resolved to Russian canonical names)
        post_bad_reason = check_blacklist(entry, blacklist)
        if post_bad_reason:
            bucket = post_bad_reason.split(":", 1)[0]
            drop_counts[bucket] += 1
            continue

        entry.score_main = score_stream(entry, jellyfin_mode=False)
        entry.score_jellyfin = score_stream(entry, jellyfin_mode=True)
        normalized.append(entry)

    return normalized, drop_counts


def filter_dead_streams(
    entries: list[StreamEntry],
    check_mode: str = "safe",
    now_ts: float | None = None,
) -> tuple[list[StreamEntry], Counter[str]]:
    """Filter expired/NXDOMAIN (safe mode) or HTTP-dead (probe mode) streams."""
    drop_counts: Counter[str] = Counter()
    if check_mode == "off":
        return entries, drop_counts

    # 1. Expired signed URLs (always safe & deterministic)
    stage1: list[StreamEntry] = []
    for e in entries:
        if is_expired_signed_url(e.url, now_ts=now_ts):
            drop_counts["expired_signed_url"] += 1
            continue
        stage1.append(e)

    # 2. Definitive DNS NXDOMAIN check
    nxdomain_hosts = check_dns_hosts([e.url for e in stage1])
    stage2: list[StreamEntry] = []
    for e in stage1:
        host = (urllib.parse.urlsplit(e.url).hostname or "").lower()
        if host in nxdomain_hosts:
            drop_counts["dns_nxdomain"] += 1
            continue
        stage2.append(e)

    if check_mode != "probe":
        return stage2, drop_counts

    # 3. Optional active HTTP probe (for local/RU runs)
    dead_urls = probe_stream_urls([e.url for e in stage2])
    stage3: list[StreamEntry] = []
    for e in stage2:
        if e.url in dead_urls:
            drop_counts["probe_failed"] += 1
            continue
        stage3.append(e)
    return stage3, drop_counts


def deduplicate_urls(entries: list[StreamEntry]) -> tuple[list[StreamEntry], int]:
    """Deduplicate identical stream URLs (normalizing http/https while preferring https).
    Preserves all significant query parameters (token, s, e, id, ...).
    """
    best_by_url_key: dict[str, StreamEntry] = {}
    duplicates = 0

    for entry in entries:
        key = normalize_url_key(entry.url)
        existing = best_by_url_key.get(key)
        if existing is None:
            best_by_url_key[key] = entry
            continue

        duplicates += 1
        entry_is_https = entry.url.lower().startswith("https://")
        existing_is_https = existing.url.lower().startswith("https://")

        # Prefer HTTPS over HTTP for the exact same normalized host+path+query;
        # otherwise prefer higher priority source / higher main score
        replace = False
        if entry_is_https and not existing_is_https:
            replace = True
        elif entry_is_https == existing_is_https:
            if (entry.source_priority, -entry.score_main) < (existing.source_priority, -existing.score_main):
                replace = True

        if replace:
            best_by_url_key[key] = entry

    return list(best_by_url_key.values()), duplicates


def group_and_sort_channels(
    entries: list[StreamEntry],
) -> list[tuple[str, list[StreamEntry]]]:
    """Group streams by canonical_key, sort mirrors by score desc, and order groups & channels."""
    by_channel: dict[str, list[StreamEntry]] = defaultdict(list)
    for e in entries:
        by_channel[e.canonical_key].append(e)

    channel_items: list[tuple[str, str, list[StreamEntry]]] = []
    for _, streams in by_channel.items():
        # Sort mirrors descending by score_main, then HTTPS, then source priority, then URL
        streams.sort(
            key=lambda s: (
                -s.score_main,
                0 if s.url.lower().startswith("https://") else 1,
                s.source_priority,
                s.url,
            )
        )
        rep = streams[0]
        # Ensure all mirrors of the channel carry uniform group_title / tvg_name
        for s in streams:
            s.group_title = rep.group_title
            s.tvg_name = rep.tvg_name
        channel_items.append((rep.group_title, rep.tvg_name, streams))

    # Strict 12-group order, then digits/Latin before Cyrillic alphabetically
    channel_items.sort(
        key=lambda item: (
            GROUP_INDEX.get(item[0], 999),
            channel_sort_key(item[1]),
        )
    )
    return [(grp, streams) for grp, _, streams in channel_items]


def run_pipeline(
    sources_path: Path,
    blacklist_path: Path,
    catalog_path: Path,
    check_mode: str = "safe",
    repo_root: Path = REPO_ROOT,
    output_main_override: Path | None = None,
    output_jellyfin_override: Path | None = None,
    dry_run: bool = False,
) -> int:
    sources_cfg = load_yaml_file(sources_path)
    blacklist_cfg = load_yaml_file(blacklist_path)
    catalog = ChannelCatalog.load(catalog_path)

    epg_cfg = sources_cfg.get("epg", {})
    pipe_cfg = sources_cfg.get("pipeline", {})
    min_channels = int(pipe_cfg.get("min_channels", 300))
    max_mirrors = int(pipe_cfg.get("max_mirrors_per_channel", 3))
    timeout_sec = int(pipe_cfg.get("request_timeout_sec", 20))
    retries = int(pipe_cfg.get("request_retries", 3))
    outputs_cfg = pipe_cfg.get("outputs", {})

    main_out = output_main_override or (repo_root / outputs_cfg.get("main_playlist", "merged_final_perfect.m3u"))
    jellyfin_out = output_jellyfin_override or (repo_root / outputs_cfg.get("jellyfin_playlist", "merged_jellyfin.m3u"))
    stats_paths = [repo_root / p for p in (outputs_cfg.get("stats_files") or ["docs/stats.json", "public/stats.json"])]

    raw_entries: list[StreamEntry] = []
    strict_source_ids: set[str] = set()
    source_reports: list[dict[str, Any]] = []
    remote_succeeded = 0

    for src in sources_cfg.get("sources", []) or []:
        src_id = str(src.get("id", "unknown"))
        src_name = str(src.get("name", src_id))
        src_type = str(src.get("type", "remote"))
        enabled = bool(src.get("enabled", True))
        priority = int(src.get("priority", 10))
        tag = str(src.get("tag", src_id))
        strict_filter = bool(src.get("strict_filter", False))
        if strict_filter:
            strict_source_ids.add(src_id)

        if not enabled:
            source_reports.append(
                {
                    "id": src_id,
                    "name": src_name,
                    "type": src_type,
                    "url": src.get("url") or src.get("path", ""),
                    "priority": priority,
                    "status": "disabled",
                    "downloaded_streams": 0,
                    "error": None,
                }
            )
            continue

        if src_type == "local":
            local_path = repo_root / str(src.get("path", "config/custom_channels.m3u"))
            if local_path.exists():
                text = local_path.read_text(encoding="utf-8")
                parsed = parse_m3u(text, source_id=src_id, source_tag=tag, source_priority=priority)
                raw_entries.extend(parsed)
                print(f"[INFO] Loaded local source '{src_id}': {len(parsed)} streams")
                source_reports.append(
                    {
                        "id": src_id,
                        "name": src_name,
                        "type": src_type,
                        "url": str(src.get("path", "")),
                        "priority": priority,
                        "status": "ok",
                        "downloaded_streams": len(parsed),
                        "error": None,
                    }
                )
            else:
                print(f"[WARN] Local source file missing: {local_path}", file=sys.stderr)
                source_reports.append(
                    {
                        "id": src_id,
                        "name": src_name,
                        "type": src_type,
                        "url": str(src.get("path", "")),
                        "priority": priority,
                        "status": "missing",
                        "downloaded_streams": 0,
                        "error": "file not found",
                    }
                )
            continue

        # Remote HTTP source
        url = str(src.get("url", "")).strip()
        text, err = fetch_url_text(url, timeout=timeout_sec, retries=retries)
        if text is None:
            print(f"[WARN] Failed to fetch '{src_id}' ({url}): {err}. Continuing with other sources.", file=sys.stderr)
            source_reports.append(
                {
                    "id": src_id,
                    "name": src_name,
                    "type": src_type,
                    "url": url,
                    "priority": priority,
                    "status": "error",
                    "downloaded_streams": 0,
                    "error": err,
                }
            )
            continue

        parsed = parse_m3u(text, source_id=src_id, source_tag=tag, source_priority=priority)
        raw_entries.extend(parsed)
        remote_succeeded += 1
        print(f"[INFO] Fetched '{src_id}': {len(parsed)} streams")
        source_reports.append(
            {
                "id": src_id,
                "name": src_name,
                "type": src_type,
                "url": url,
                "priority": priority,
                "status": "ok",
                "downloaded_streams": len(parsed),
                "error": None,
            }
        )

    if remote_succeeded == 0 and not raw_entries:
        print("[ERROR] No sources could be downloaded. Refusing to overwrite existing playlists.", file=sys.stderr)
        return 2

    normalized, drop_norm = resolve_and_normalize_entries(
        raw_entries, catalog, blacklist_cfg, strict_source_ids
    )
    deduped, dup_count = deduplicate_urls(normalized)
    alive, drop_dead = filter_dead_streams(deduped, check_mode=check_mode)
    grouped = group_and_sort_channels(alive)

    main_text, main_meta = render_main_playlist(grouped, epg_cfg, max_mirrors=max_mirrors)
    jellyfin_text, jellyfin_meta = render_jellyfin_playlist(grouped, epg_cfg)

    # Safety threshold check (< 300 channels => abort without touching existing outputs!)
    if main_meta["unique_channels"] < min_channels or jellyfin_meta["total_channels"] < min_channels:
        print(
            f"[ERROR] Resulting channel count below minimum threshold ({min_channels}): "
            f"main={main_meta['unique_channels']} unique ({main_meta['total_streams']} streams), "
            f"jellyfin={jellyfin_meta['total_channels']}. Existing .m3u files NOT overwritten.",
            file=sys.stderr,
        )
        return 2

    now_utc = dt.datetime.now(dt.timezone.utc)
    now_msk = now_utc + dt.timedelta(hours=3)

    all_drops = dict(drop_norm)
    for k, v in drop_dead.items():
        all_drops[k] = all_drops.get(k, 0) + v

    groups_breakdown = [
        {
            "name": grp,
            "main_streams": main_meta["groups_streams"].get(grp, 0),
            "main_channels": main_meta["groups_channels"].get(grp, 0),
            "jellyfin_channels": jellyfin_meta["groups_channels"].get(grp, 0),
        }
        for grp in GROUP_ORDER
    ]

    stats_payload: dict[str, Any] = {
        "updated_at_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "updated_at_msk": now_msk.strftime("%Y-%m-%d %H:%M:%S MSK"),
        "check_mode": check_mode,
        "epg": {
            "primary": epg_cfg.get("primary", "https://iptvx.one/epg/epg.xml.gz"),
            "fallback": epg_cfg.get("fallback", "http://epg.it999.ru/epg2.xml.gz"),
        },
        "sources": source_reports,
        "pipeline_summary": {
            "total_downloaded": len(raw_entries),
            "duplicates_removed": dup_count,
            "filtered_out_total": sum(all_drops.values()),
            "filtered_breakdown": all_drops,
            "max_mirrors_per_channel": max_mirrors,
        },
        "playlists": {
            "main": {
                "filename": main_out.name,
                "total_streams": main_meta["total_streams"],
                "unique_channels": main_meta["unique_channels"],
            },
            "jellyfin": {
                "filename": jellyfin_out.name,
                "total_channels": jellyfin_meta["total_channels"],
            },
        },
        "groups": groups_breakdown,
    }

    if dry_run:
        print(
            f"[DRY-RUN OK] main={main_meta['total_streams']} streams ({main_meta['unique_channels']} channels), "
            f"jellyfin={jellyfin_meta['total_channels']} channels, dup_removed={dup_count}"
        )
        return 0

    atomic_write_text(main_out, main_text)
    atomic_write_text(jellyfin_out, jellyfin_text)
    stats_json = json.dumps(stats_payload, ensure_ascii=False, indent=2) + "\n"
    for sp in stats_paths:
        atomic_write_text(sp, stats_json)

    print(
        f"[OK] Built playlists: {main_out.name} ({main_meta['total_streams']} streams / "
        f"{main_meta['unique_channels']} channels), {jellyfin_out.name} "
        f"({jellyfin_meta['total_channels']} channels), duplicates removed={dup_count}"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Merge and normalize Russian IPTV playlists.")
    parser.add_argument("--sources", default=str(REPO_ROOT / "config" / "sources.yaml"))
    parser.add_argument("--blacklist", default=str(REPO_ROOT / "config" / "blacklist.yaml"))
    parser.add_argument("--catalog", default=str(REPO_ROOT / "config" / "channel_catalog.json"))
    parser.add_argument(
        "--check-mode",
        choices=("safe", "probe", "off"),
        default="safe",
        help="Link checking mode: safe (syntax+expired+NXDOMAIN), probe (HTTP HEAD/GET), or off",
    )
    parser.add_argument("--output-main", default=None)
    parser.add_argument("--output-jellyfin", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    return run_pipeline(
        sources_path=Path(args.sources),
        blacklist_path=Path(args.blacklist),
        catalog_path=Path(args.catalog),
        check_mode=args.check_mode,
        output_main_override=Path(args.output_main) if args.output_main else None,
        output_jellyfin_override=Path(args.output_jellyfin) if args.output_jellyfin else None,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    raise SystemExit(main())
