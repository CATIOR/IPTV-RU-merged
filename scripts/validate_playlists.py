#!/usr/bin/env python3
"""Automated validation suite for generated IPTV playlists.

Checks:
  - Valid UTF-8 encoding
  - Valid #EXTM3U header with iptvx.one EPG (and without broken iptv-org EPG URL)
  - Minimum 300 channels in both merged_final_perfect.m3u and merged_jellyfin.m3u
  - Exactly 0 duplicate URLs (scheme-normalized) in each playlist
  - Exactly 0 duplicate tvg-id in merged_jellyfin.m3u and sequential tvg-chno="1..N"
  - Zero .mpd or /udp/ streams in merged_jellyfin.m3u; zero /iframe/ URLs anywhere
  - All groups belong strictly to the 12 canonical Russian groups in fixed order
  - Only whitelisted federal channels in 'Федеральные каналы'
  - Zero blacklisted streams/logos/stubs, zero quoted EXTVLCOPT values, zero untranslated English tags
"""

from __future__ import annotations

import argparse
import re
import sys
import urllib.parse
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from iptv_lib import (
    GROUP_INDEX,
    check_blacklist,
    is_federal_channel,
    load_yaml_file,
    normalize_url_key,
    parse_m3u,
)


def validate_playlist_file(
    path: Path,
    blacklist: dict,
    min_channels: int = 300,
    is_jellyfin: bool = False,
) -> list[str]:
    errors: list[str] = []
    if not path.exists():
        return [f"Missing file: {path}"]

    try:
        raw_bytes = path.read_bytes()
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        return [f"{path.name}: Invalid UTF-8 encoding: {exc}"]

    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines or not lines[0].startswith("#EXTM3U"):
        errors.append(f"{path.name}: First line must start with #EXTM3U")
    else:
        header = lines[0]
        if "iptvx.one/epg/epg.xml.gz" not in header:
            errors.append(f"{path.name}: Header missing primary iptvx.one EPG URL")
        if "iptv-org.github.io/epg/guides/ru/epg.xml.gz" in header:
            errors.append(f"{path.name}: Header still contains broken iptv-org EPG URL")

    for idx, line in enumerate(lines, 1):
        if line.startswith("#EXTVLCOPT:"):
            if '="' in line and line.endswith('"'):
                errors.append(f"{path.name}:{idx}: Quoted #EXTVLCOPT value not stripped: {line}")
        if line.startswith("#EXTINF:"):
            if "[Not 24/7]" in line or "[Geo-blocked]" in line:
                errors.append(f"{path.name}:{idx}: Untranslated English tag found: {line}")
            if "hustler-tv.png" in line.lower() or "/picons/18.png" in line.lower():
                errors.append(f"{path.name}:{idx}: Forbidden broken logo found: {line}")

    entries = parse_m3u(text, source_id=path.name)
    if len(entries) < min_channels:
        errors.append(f"{path.name}: Expected >= {min_channels} entries, got {len(entries)}")

    seen_urls: set[str] = set()
    dup_urls: list[str] = []
    seen_tvg_ids: set[str] = set()
    dup_tvg_ids: list[str] = []
    last_group_idx = -1
    bad_groups: set[str] = set()
    blacklist_hits: list[str] = []
    non_federal_hits: list[str] = []

    for e in entries:
        ukey = normalize_url_key(e.url)
        if ukey in seen_urls:
            dup_urls.append(e.url)
        seen_urls.add(ukey)

        if "/iframe/" in e.url.lower():
            errors.append(f"{path.name}: /iframe/ HTML player URL leaked: {e.url}")

        if "red bull" in e.tvg_name.lower() and "eurosport" in e.tvg_id.lower():
            errors.append(f"{path.name}: Red Bull still bound to eurosport tvg-id: {e.tvg_id}")

        if e.group_title not in GROUP_INDEX:
            bad_groups.add(e.group_title)
        else:
            g_idx = GROUP_INDEX[e.group_title]
            if g_idx < last_group_idx:
                errors.append(
                    f"{path.name}: Group order violation: '{e.group_title}' appeared after higher group index"
                )
            last_group_idx = g_idx

        if e.group_title == "Федеральные каналы" and not is_federal_channel(e.tvg_name):
            non_federal_hits.append(e.tvg_name)

        reason = check_blacklist(e, blacklist)
        if reason:
            blacklist_hits.append(f"{e.tvg_name} ({reason})")

        if is_jellyfin:
            tid = e.tvg_id.strip().lower()
            if not tid:
                errors.append(f"{path.name}: Empty tvg-id on channel '{e.tvg_name}'")
            elif tid in seen_tvg_ids:
                dup_tvg_ids.append(e.tvg_id)
            seen_tvg_ids.add(tid)
            if e.geo_blocked:
                errors.append(f"{path.name}: Geo-blocked stream present in Jellyfin playlist: {e.display_name}")
            path_low = urllib.parse.urlsplit(e.url.lower()).path
            if ".mpd" in path_low:
                errors.append(f"{path.name}: .mpd stream present in Jellyfin playlist: {e.url}")
            if "/udp/" in e.url.lower():
                errors.append(f"{path.name}: /udp/ stream present in Jellyfin playlist: {e.url}")

    if dup_urls:
        errors.append(f"{path.name}: Found {len(dup_urls)} duplicate URL(s), e.g. {dup_urls[0]}")
    if bad_groups:
        errors.append(f"{path.name}: Non-canonical group-title(s): {sorted(bad_groups)}")
    if non_federal_hits:
        errors.append(f"{path.name}: Non-federal channel(s) in 'Федеральные каналы': {sorted(set(non_federal_hits))[:10]}")
    if blacklist_hits:
        errors.append(f"{path.name}: Found {len(blacklist_hits)} blacklisted entry(s), e.g. {blacklist_hits[0]}")

    if is_jellyfin:
        if dup_tvg_ids:
            errors.append(f"{path.name}: Found {len(dup_tvg_ids)} duplicate tvg-id(s), e.g. {dup_tvg_ids[0]}")
        chnos = [
            int(m.group(1))
            for l in lines
            if l.startswith("#EXTINF:")
            for m in [re.search(r'tvg-chno="(\d+)"', l)]
            if m
        ]
        expected = list(range(1, len(entries) + 1))
        if chnos != expected:
            errors.append(
                f"{path.name}: tvg-chno must be sequential 1..{len(entries)} (found {len(chnos)} values)"
            )

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate generated IPTV playlists.")
    parser.add_argument("--main", default=str(REPO_ROOT / "merged_final_perfect.m3u"))
    parser.add_argument("--jellyfin", default=str(REPO_ROOT / "merged_jellyfin.m3u"))
    parser.add_argument("--blacklist", default=str(REPO_ROOT / "config" / "blacklist.yaml"))
    parser.add_argument("--min-channels", type=int, default=300)
    args = parser.parse_args()

    blacklist = load_yaml_file(args.blacklist)
    errors: list[str] = []
    errors.extend(validate_playlist_file(Path(args.main), blacklist, args.min_channels, is_jellyfin=False))
    errors.extend(validate_playlist_file(Path(args.jellyfin), blacklist, args.min_channels, is_jellyfin=True))

    if errors:
        print("[FAIL] Playlist validation failed:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(
        f"[PASS] Both playlists validated successfully "
        f"(UTF-8, >= {args.min_channels} channels, 0 URL/tvg-id dupes, strict federal whitelist, no .mpd/udp in Jellyfin)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
