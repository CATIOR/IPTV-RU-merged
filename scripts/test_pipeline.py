#!/usr/bin/env python3
"""Unit tests for the IPTV-RU-merged Python automation pipeline."""

from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from iptv_lib import (
    ChannelCatalog,
    StreamEntry,
    check_blacklist,
    check_pre_probe_dead_url,
    enforce_federal_whitelist,
    extract_clean_tvg_name,
    extract_variant_marker,
    is_expired_signed_url,
    is_federal_channel,
    load_yaml_file,
    localize_display_tags,
    map_donor_group,
    normalize_channel_name,
    normalize_url_key,
    parse_m3u,
    probe_url,
    render_jellyfin_playlist,
    render_main_playlist,
    sanitize_entry_identity,
    sanitize_vlc_opt,
    score_stream,
)
from merge_iptv import (
    deduplicate_urls,
    group_and_sort_channels,
    resolve_and_normalize_entries,
    run_pipeline,
)


class _FakeResponse:
    def __init__(self, status: int, body: bytes, content_type: str = "application/vnd.apple.mpegurl"):
        self.status = status
        self._buf = io.BytesIO(body)
        self.headers = {"Content-Type": content_type}

    def getcode(self) -> int:
        return self.status

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None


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
            extract_clean_tvg_name("Звезда HD (1080p) [Not 24/7] | Auto"),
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
            ("СТС Love", "sts-love", "Развлекательные и хобби", "http://okkotv-live.cdnvideo.ru/channel/Fashion_TV_HD.m3u8"),
            ("Театр", "teatr", "Познавательные и наука", "http://okkotv-live.cdnvideo.ru/channel/Sochi_HD.m3u8"),
            ("Okko Футбол", "okko", "Спортивные", "http://cdn.example.ru/Setanta1/index.m3u8"),
            ("KinoSat", "kinosat", "Кино и сериалы", "http://cdn.example.ru/Kineko/index.m3u8"),
            ("Big Planet", "bigplanet", "Познавательные и наука", "http://cdn.example.ru/Nat_Geo_Wild/index.m3u8"),
            ("Investigation Discovery", "id", "Познавательные и наука", "http://cdn.example.ru/HD_life/index.m3u8"),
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

    def test_pre_probe_dead_url_decoders(self) -> None:
        now = 1_750_000_000
        # 1. /iframe/
        self.assertEqual(
            check_pre_probe_dead_url("https://player.smotrim.ru/iframe/stream/live_id/2961?43e=4.m3u8", now_ts=now),
            "iframe_player_url",
        )
        # 2. Expired drmreq JWT
        hdr = base64.urlsafe_b64encode(b'{"alg":"HS256"}').decode().rstrip("=")
        pay_exp = base64.urlsafe_b64encode(json.dumps({"exp": 1_692_735_078}).encode()).decode().rstrip("=")
        pay_ok = base64.urlsafe_b64encode(json.dumps({"exp": 2_092_735_078}).encode()).decode().rstrip("=")
        self.assertEqual(
            check_pre_probe_dead_url(f"https://stream-msk-14.ott.tricolor.tv/plst.m3u8?drmreq={hdr}.{pay_exp}.sig", now_ts=now),
            "expired_drmreq_jwt",
        )
        self.assertIsNone(
            check_pre_probe_dead_url(f"https://stream-msk-14.ott.tricolor.tv/plst.m3u8?drmreq={hdr}.{pay_ok}.sig", now_ts=now),
        )
        # 3. Expired streaming-iptv.voka.tv
        voka_exp = base64.urlsafe_b64encode(json.dumps({"expiration_date": "2023-09-12T18:54:12Z"}).encode()).decode()
        voka_ok = base64.urlsafe_b64encode(json.dumps({"expiration_date": "2035-09-12T18:54:12Z"}).encode()).decode()
        self.assertEqual(
            check_pre_probe_dead_url(f"http://streaming-iptv.voka.tv/{voka_exp}/sig/ip_v5/5.m3u8", now_ts=now),
            "expired_voka_url",
        )
        self.assertIsNone(
            check_pre_probe_dead_url(f"http://streaming-iptv.voka.tv/{voka_ok}/sig/ip_v5/5.m3u8", now_ts=now),
        )
        # 4. /expires/ in milliseconds and seconds
        self.assertEqual(
            check_pre_probe_dead_url("https://vsd120.mycdn.me/hls/123.m3u8/expires/1692602945800/index.m3u8", now_ts=now),
            "expired_signed_url",
        )
        self.assertIsNone(
            check_pre_probe_dead_url("https://vsd120.mycdn.me/hls/123.m3u8/expires/2092602945800/index.m3u8", now_ts=now),
        )
        # 5. e=<unix_ts>
        self.assertTrue(is_expired_signed_url("https://bl.rutube.ru/livestream/abc/index.m3u8?e=1700000000&s=sig", now_ts=now))
        self.assertFalse(is_expired_signed_url("https://bl.rutube.ru/livestream/abc/index.m3u8?e=2077050299&s=sig", now_ts=now))

    def test_probe_url_headers_payload_and_ru_cdn_protection(self) -> None:
        captured_headers: dict[str, str] = {}

        def fake_urlopen_hls_ok(req, timeout=6):
            captured_headers.clear()
            for k, v in req.header_items():
                captured_headers[k.lower()] = v
            return _FakeResponse(200, b"#EXTM3U\n#EXT-X-VERSION:3\n", "application/vnd.apple.mpegurl")

        s_wink = StreamEntry(
            "domashny", "Домашний", "", "Федеральные каналы", "Домашний",
            "https://zabava-htlive.cdn.ngenix.net/hls/CH_DOMASHNIY/variant.m3u8",
            vlc_opts=[
                "#EXTVLCOPT:http-user-agent=WINK/1.80.1 (AndroidTV/9)",
                "#EXTVLCOPT:http-referrer=https://wink.ru/",
            ],
        )
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen_hls_ok):
            ok, tag = probe_url(s_wink, timeout=4)
        self.assertTrue(ok)
        self.assertEqual(tag, "ok_hls")
        self.assertEqual(captured_headers.get("user-agent"), "WINK/1.80.1 (AndroidTV/9)")
        self.assertEqual(captured_headers.get("referer"), "https://wink.ru/")
        self.assertEqual(captured_headers.get("range"), "bytes=0-511")

        # HLS returning HTTP 200 with HTML stub -> DEAD
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_FakeResponse(200, b"<html><body>Stream offline</body></html>", "text/html"),
        ):
            ok, tag = probe_url(s_wink, timeout=4)
        self.assertFalse(ok)
        self.assertEqual(tag, "hls_missing_extm3u")

        # Radio stream returning HTTP 200 with audio/mpeg -> ALIVE
        s_radio = StreamEntry("radio", "Радио", "", "Радио и веб-камеры", "Радио", "https://icecast.example.org/radio128")
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_FakeResponse(200, b"\xff\xfb\x90\x00audio", "audio/mpeg"),
        ):
            ok, tag = probe_url(s_radio, timeout=4)
        self.assertTrue(ok)
        self.assertEqual(tag, "ok_stream")

        # RU-CDN whitelist returning 403 -> geo-protected RU CDN (ALIVE)
        http_403 = urllib.error.HTTPError(s_wink.url, 403, "Forbidden", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=http_403):
            ok, tag = probe_url(s_wink, timeout=4)
        self.assertTrue(ok)
        self.assertEqual(tag, "geo-protected RU CDN")

        # RU-CDN whitelist timing out -> geo-protected RU CDN (ALIVE)
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            ok, tag = probe_url(s_wink, timeout=4)
        self.assertTrue(ok)
        self.assertEqual(tag, "geo-protected RU CDN")

        # RU-CDN returning 404 -> DEAD
        http_404 = urllib.error.HTTPError(s_wink.url, 404, "Not Found", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=http_404):
            ok, tag = probe_url(s_wink, timeout=4)
        self.assertFalse(ok)

        # Third-party server returning 403 or timeout -> DEAD
        s_third = StreamEntry("x", "X", "", "Кино и сериалы", "X", "http://random-ott.example.com/live/index.m3u8")
        with mock.patch("urllib.request.urlopen", side_effect=http_403):
            ok, _ = probe_url(s_third, timeout=4)
        self.assertFalse(ok)
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            ok, _ = probe_url(s_third, timeout=4)
        self.assertFalse(ok)

    def test_federal_whitelist_and_latin_cyrillic_aliases(self) -> None:
        self.assertTrue(is_federal_channel("Первый канал"))
        self.assertTrue(is_federal_channel("РЕН ТВ International"))
        self.assertTrue(is_federal_channel("МИР (+2)"))
        self.assertTrue(is_federal_channel("Channel 5"))
        self.assertTrue(is_federal_channel("Russia-1"))
        self.assertTrue(is_federal_channel("Russia-K"))

        # Non-federal International channels must NEVER land in Федеральные каналы
        for ch, expected_grp in [
            ("Radio Delta TV International", "Радио и веб-камеры"),
            ("RTG International", "Познавательные и наука"),
            ("Охотник и Рыболов International", "Познавательные и наука"),
            ("Городской Телеканал", "Региональные каналы"),
            ("БелМузТВ", "Музыкальные"),
        ]:
            self.assertFalse(is_federal_channel(ch))
            grp = map_donor_group("International", ch)
            self.assertNotEqual(grp, "Федеральные каналы")
            self.assertEqual(grp, expected_grp)

        # Latin <-> Cyrillic alias equivalence
        pairs = [
            ("2х2", "2x2"),
            ("Channel 5", "Пятый канал"),
            ("Russia-1", "Россия 1"),
            ("Russia-K", "Россия К"),
            ("Dom kino Premium", "Дом кино Премиум"),
            ("Sankt-Peterburg", "Санкт-Петербург"),
            ("Unknown Russia", "Неизвестная Россия"),
            ("Match! Premier", "Матч Премьер"),
            ("KHL Prime", "КХЛ Прайм"),
            ("Start Triumf", "Старт Триумф"),
            ("Ani", "Ани"),
            ("Cinema", "Синема"),
            ("Krik-TV", "Крик ТВ"),
            ("Don 24", "Дон 24"),
            ("Tochka TV", "Точка ТВ"),
            ("Zoo TV", "Зоо ТВ"),
            ("Kto est kto", "Кто Есть Кто"),
            ("Teleputeshestviya", "Телепутешествия"),
            ("A1", "Amedia 1"),
            ("A2", "Amedia 2"),
        ]
        for left, right in pairs:
            self.assertEqual(
                normalize_channel_name(left),
                normalize_channel_name(right),
                f"Expected '{left}' to normalize equal to '{right}'",
            )

        # Red Bull unlinked from eurosport2-cee
        rb = StreamEntry("eurosport2-cee", "Red Bull TV", "", "Спортивные", "Red Bull TV", "https://rbmn-live.akamaized.net/master.m3u8")
        sanitize_entry_identity(rb)
        self.assertEqual(rb.tvg_id, "red-bull-tv")
        self.assertEqual(rb.group_title, "Спортивные")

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

    def test_scoring_rules_and_source_bonus(self) -> None:
        seed = StreamEntry(
            "ntv", "НТВ", "", "Федеральные каналы", "НТВ HD (1080p)",
            "https://cdn-dvr.ntv.ru/ntv0_hd/index.m3u8",
            source_score_bonus=20,
        )
        iptvru = StreamEntry(
            "ntv", "НТВ", "", "Федеральные каналы", "НТВ HD (1080p)",
            "https://cdn-dvr.ntv.ru/ntv0_hd/index.m3u8",
            source_score_bonus=-20,
        )
        self.assertEqual(score_stream(seed) - score_stream(iptvru), 40)

    def test_jellyfin_excludes_mpd_and_udp(self) -> None:
        s_mpd = StreamEntry("ch1", "Тест 1", "", "Кино и сериалы", "Тест 1", "https://edge1.1internet.tv/dash/1tv.mpd")
        s_udp = StreamEntry("ch2", "Тест 2", "", "Региональные каналы", "Тест 2", "http://91.214.48.158:4022/udp/224.2.2.4:10000")
        s_hls = StreamEntry("ch3", "Тест 3", "", "Кино и сериалы", "Тест 3", "https://cdnvideo.ru/ch3/index.m3u8")

        grouped = [
            ("Кино и сериалы", [s_mpd]),
            ("Региональные каналы", [s_udp]),
            ("Кино и сериалы", [s_hls]),
        ]
        epg = {"primary": "https://iptvx.one/epg/epg.xml.gz"}
        jf_text, jf_meta = render_jellyfin_playlist(grouped, epg)
        self.assertEqual(jf_meta["total_channels"], 1)
        self.assertNotIn(".mpd", jf_text)
        self.assertNotIn("/udp/", jf_text)
        self.assertIn("ch3/index.m3u8", jf_text)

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
        parsed = parse_m3u(sample_m3u, source_id="iptv_org_rus", source_priority=2)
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
