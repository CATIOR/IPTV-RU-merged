#!/usr/bin/env python3
"""Unit tests for the IPTV-RU-merged Python automation pipeline."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from iptv_lib import (
    ChannelCatalog,
    StreamEntry,
    check_blacklist,
    extract_clean_tvg_name,
    extract_variant_marker,
    is_expired_signed_url,
    load_yaml_file,
    localize_display_tags,
    normalize_url_key,
    parse_m3u,
    render_jellyfin_playlist,
    render_main_playlist,
    sanitize_vlc_opt,
    score_stream,
)
from merge_iptv import (
    deduplicate_urls,
    group_and_sort_channels,
    resolve_and_normalize_entries,
    run_pipeline,
)


class PipelineUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.blacklist = load_yaml_file(REPO_ROOT / "config" / "blacklist.yaml")
        self.catalog = ChannelCatalog.load(REPO_ROOT / "config" / "channel_catalog.json")

    def test_sanitize_vlc_opt_strips_outer_quotes(self) -> None:
        self.assertEqual(
            sanitize_vlc_opt('#EXTVLCOPT:http-user-agent="WINK/1.80.1 (AndroidTV/9) HlsWinkPlayer"'),
            "#EXTVLCOPT:http-user-agent=WINK/1.80.1 (AndroidTV/9) HlsWinkPlayer",
        )
        self.assertEqual(
            sanitize_vlc_opt("#EXTVLCOPT:http-referrer=https://example.ru/"),
            "#EXTVLCOPT:http-referrer=https://example.ru/",
        )

    def test_localize_and_clean_tvg_name(self) -> None:
        self.assertEqual(
            localize_display_tags("Первый канал HD (1080p) [Not 24/7] [Geo-blocked]"),
            "Первый канал HD (1080p) [Не 24/7] [Заблокирован]",
        )
        self.assertEqual(
            extract_clean_tvg_name("Звезда HD (1080p) [Not 24/7]"),
            "Звезда HD",
        )

    def test_variant_separation_plus_and_international(self) -> None:
        self.assertEqual(extract_variant_marker("Mir.ru@Plus2", "МИР"), "plus2")
        self.assertEqual(extract_variant_marker("Mir.ru@Plus4", "МИР"), "plus4")
        self.assertEqual(extract_variant_marker("Mir.ru@Plus7", "МИР"), "plus7")
        self.assertEqual(extract_variant_marker("RENTVInternational.ru@SD", "РЕН ТВ International"), "int")
        self.assertEqual(extract_variant_marker("rentv", "РЕН ТВ"), "")

    def test_blacklist_mismatched_and_stubs(self) -> None:
        bad_cases = [
            ("Мир Сериала", "MirSeriala.ru@SD", "Кино и сериалы", "http://45.145.32.13:20440/ctc_kids_hd/index.m3u8"),
            ("Bridge TV", "BRIDGE.ru@SD", "Музыкальные", "http://194.143.148.28:8080/RT_DOC/index.m3u8"),
            ("Хорошее кино", "HorosheeKino.ru@SD", "Кино и сериалы", "https://live-rian.cdnvideo.ru/rian/rus-radio/playlist.m3u8"),
            ("Лапки Live", "LapkiLive.ru@SD", "Развлекательные и хобби", "http://45.145.32.13:20440/unikum/index.m3u8"),
            ("Тонус", "Tonus.ru@SD", "Развлекательные и хобби", "http://194.143.148.28:8080/Mir24/index.m3u8"),
            ("T.ME/iptv_promo", "promo", "Новости", "https://example.org/live.m3u8"),
            ("ПОДДЕРЖКА КАНАЛА", "info", "Новости", "https://example.org/live.m3u8"),
            ("ОБНОВЛЕНИЕ: 01.01", "upd", "Новости", "https://example.org/live.m3u8"),
            ("Кино", "cinema", "Кино и сериалы", "https://cdn.example.org/intro.mp4"),
            ("Заглушка", "no_epg", "Новости", "https://cdn.example.org/live.m3u8"),
            ("Night Club", "night", "18+", "https://cdn.example.org/live.m3u8"),
            ("Adult HD", "adult", "Взрослые", "https://cdn.example.org/live.m3u8"),
        ]
        for name, tid, grp, url in bad_cases:
            entry = StreamEntry(tid, name, "", grp, name, url)
            self.assertIsNotNone(check_blacklist(entry, self.blacklist), f"Should block {name} -> {url}")

        good = StreamEntry("pervy", "Первый канал", "", "Федеральные каналы", "Первый канал", "https://stream.smotrim.ru/hls/1tv.m3u8")
        self.assertIsNone(check_blacklist(good, self.blacklist))

    def test_url_dedup_prefers_https_and_preserves_query(self) -> None:
        e_http = StreamEntry("ntv", "НТВ", "", "Федеральные каналы", "НТВ", "http://fs.uplink.kz/ntv/mono.m3u8?token=abc")
        e_https = StreamEntry("ntv", "НТВ", "", "Федеральные каналы", "НТВ", "https://fs.uplink.kz/ntv/mono.m3u8?token=abc")
        e_other_tok = StreamEntry("ntv", "НТВ", "", "Федеральные каналы", "НТВ", "https://fs.uplink.kz/ntv/mono.m3u8?token=xyz")

        self.assertEqual(normalize_url_key(e_http.url), normalize_url_key(e_https.url))
        self.assertNotEqual(normalize_url_key(e_https.url), normalize_url_key(e_other_tok.url))

        deduped, dups = deduplicate_urls([e_http, e_https, e_other_tok])
        self.assertEqual(dups, 1)
        self.assertEqual(len(deduped), 2)
        self.assertTrue(any(e.url == e_https.url for e in deduped))
        self.assertTrue(any(e.url == e_other_tok.url for e in deduped))

    def test_expired_signed_url_detection(self) -> None:
        now = 1_750_000_000
        expired = "https://bl.rutube.ru/livestream/abc/index.m3u8?e=1700000000&s=sig"
        valid = "https://bl.rutube.ru/livestream/abc/index.m3u8?e=2077050299&s=sig"
        plain = "https://stream.smotrim.ru/hls2/russia_hd/playlist_6.m3u8"
        self.assertTrue(is_expired_signed_url(expired, now_ts=now))
        self.assertFalse(is_expired_signed_url(valid, now_ts=now))
        self.assertFalse(is_expired_signed_url(plain, now_ts=now))

    def test_scoring_rules(self) -> None:
        best = StreamEntry(
            "ntv", "НТВ", "", "Федеральные каналы", "НТВ HD (1080p)",
            "https://cdn-dvr.ntv.ru/ntv0_hd/index.m3u8",
        )
        mpd_geo = StreamEntry(
            "ntv", "НТВ", "", "Федеральные каналы", "НТВ (576p) [Заблокирован] [Не 24/7]",
            "http://45.145.32.13/ntv/manifest.mpd",
            vlc_opts=["#EXTVLCOPT:http-user-agent=WINK/1.0"],
            geo_blocked=True,
            not_24_7=True,
        )
        self.assertGreater(score_stream(best, jellyfin_mode=False), score_stream(mpd_geo, jellyfin_mode=False))
        self.assertGreater(score_stream(best, jellyfin_mode=True), score_stream(mpd_geo, jellyfin_mode=True))

    def test_catalog_bugfixes_and_jellyfin_unique_ids(self) -> None:
        sample_m3u = """#EXTM3U
#EXTINF:-1 tvg-id="RENTV.ru@SD" tvg-logo="https://iptvx.one/picons/18.png" group-title="General",РЕН ТВ (576p)
https://stream.smotrim.ru/hls/rentv.m3u8
#EXTINF:-1 tvg-id="horrortv" tvg-logo="https://iptvx.one/picons/hustler-tv.png" group-title="Movies",Horror TV (720p)
https://cdnvideo.ru/horrortv/index.m3u8
#EXTINF:-1 tvg-id="avto24" tvg-logo="http://epg.it999.ru/img2/2008.png" group-title="Развлекательные и хобби",АВТО 24
https://cdnvideo.ru/avto24/index.m3u8
#EXTINF:-1 tvg-id="no_epg_cinema" tvg-logo="https://iptvx.one/picons/rvision.png" group-title="Кинозалы",Retrovision Classic
https://cdnvideo.ru/retro1/index.m3u8
#EXTINF:-1 tvg-id="no_epg_cinema" tvg-logo="https://iptvx.one/picons/rvision.png" group-title="Кинозалы",Retrovision Motor
https://cdnvideo.ru/retro2/index.m3u8
#EXTINF:-1 tvg-id="HorosheeKino.ru@SD" group-title="Movies",Horoshee Kino (720p)
https://live-rian.cdnvideo.ru/rian/rus-radio/playlist.m3u8
"""
        parsed = parse_m3u(sample_m3u, source_id="iptv_org_ru", source_priority=2)
        norm, drops = resolve_and_normalize_entries(parsed, self.catalog, self.blacklist, set())
        self.assertEqual(drops.get("mismatched_stream", 0), 1)
        grouped = group_and_sort_channels(norm)

        epg = {"primary": "https://iptvx.one/epg/epg.xml.gz", "fallback": "http://epg.it999.ru/epg2.xml.gz"}
        main_text, _ = render_main_playlist(grouped, epg, max_mirrors=3)
        jf_text, jf_meta = render_jellyfin_playlist(grouped, epg)

        self.assertIn('tvg-id="rentv"', main_text)
        self.assertIn('tvg-logo="https://iptvx.one/picons/rentv.png"', main_text)
        self.assertNotIn("hustler-tv.png", main_text)
        self.assertNotIn("/picons/18.png", main_text)
        self.assertIn('group-title="Познавательные и наука",Авто24', main_text)

        # Jellyfin uniqueness check for Retrovision Classic / Motor
        self.assertEqual(jf_meta["total_channels"], 5)
        self.assertIn('tvg-id="no_epg_retrovision_classic"', jf_text)
        self.assertIn('tvg-id="no_epg_retrovision_motor"', jf_text)
        self.assertIn('tvg-chno="1"', jf_text)
        self.assertIn('tvg-chno="5"', jf_text)

    def test_safety_threshold_prevents_overwriting_existing_playlists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            main_file = root / "merged_final_perfect.m3u"
            jf_file = root / "merged_jellyfin.m3u"
            main_file.write_text("#EXTM3U\nSENTINEL_MAIN\n", encoding="utf-8")
            jf_file.write_text("#EXTM3U\nSENTINEL_JF\n", encoding="utf-8")

            tiny_local = root / "tiny.m3u"
            tiny_local.write_text(
                "#EXTM3U\n#EXTINF:-1 tvg-id=\"pervy\",Первый канал\nhttps://stream.smotrim.ru/1.m3u8\n",
                encoding="utf-8",
            )
            src_yaml = root / "sources.yaml"
            src_yaml.write_text(
                f"""epg:
  primary: "https://iptvx.one/epg/epg.xml.gz"
pipeline:
  min_channels: 300
  max_mirrors_per_channel: 3
sources:
  - id: "local_only"
    name: "Tiny"
    type: "local"
    path: "{tiny_local.name}"
    priority: 0
    enabled: true
""",
                encoding="utf-8",
            )
            rc = run_pipeline(
                sources_path=src_yaml,
                blacklist_path=REPO_ROOT / "config" / "blacklist.yaml",
                catalog_path=REPO_ROOT / "config" / "channel_catalog.json",
                check_mode="off",
                repo_root=root,
                output_main_override=main_file,
                output_jellyfin_override=jf_file,
            )
            self.assertNotEqual(rc, 0)
            self.assertIn("SENTINEL_MAIN", main_file.read_text(encoding="utf-8"))
            self.assertIn("SENTINEL_JF", jf_file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
