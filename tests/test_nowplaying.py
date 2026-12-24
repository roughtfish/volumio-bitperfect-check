"""Tests for nowplaying.py.

Run from the repository root with:
    python -m unittest discover -s tests -v

They use only the standard library and never touch the network, Volumio,
Discogs, Last.fm or a TV: everything outside the program is simulated.
"""

import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "nowplaying"))

import nowplaying as n  # noqa: E402


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TextHelpers(unittest.TestCase):
    def test_version_format(self):
        self.assertRegex(n.VERSION, r"^\d+\.\d+\.\d+$")

    def test_norm_strips_remaster_tags(self):
        self.assertEqual(n.norm("Move on Up (2019 Remaster)"), n.norm("Move On Up"))
        self.assertEqual(n.norm("Superfly - 2019 Remaster"), "superfly")
        self.assertEqual(n.norm("The Felice Brothers"), "felice brothers")

    def test_clean_title_keeps_case(self):
        self.assertEqual(n.clean_title("Move on Up (2019 Remaster)"), "Move on Up")
        self.assertEqual(n.clean_title("Keep On Keeping On (Deluxe Edition)"), "Keep On Keeping On")

    def test_clean_artist(self):
        self.assertEqual(n.clean_artist("Lorde (2)*"), "Lorde")

    def test_dates_and_money(self):
        self.assertEqual(n.format_added("2019-02-08T10:00:00-08:00"), "8 Feb 2019")
        self.assertEqual(n.format_added(""), "")
        self.assertEqual(n.money({"value": 43.18, "currency": "GBP"}), "\u00a343.18")
        self.assertEqual(n.money(None), "")

    def test_time_ago(self):
        now = time.time()
        self.assertEqual(n.time_ago(now - 120), "2 minutes ago")
        self.assertEqual(n.time_ago(now - 3 * 86400), "3 days ago")
        self.assertEqual(n.time_ago(now - 21 * 86400), "3 weeks ago")
        self.assertEqual(n.time_ago(now - 4 * 365 * 86400), "4 years ago")

    def test_khz_formatting(self):
        self.assertEqual(n.fmt_khz(44.1), "44.1")
        self.assertEqual(n.fmt_khz(192.0), "192")


class LedAndFirmware(unittest.TestCase):
    def test_led_colours_older_manual_is_the_default(self):
        # Checked against a real Zen DAC V2 on firmware 7.6b
        self.assertEqual(n.led_colour(False, 44100, None)["name"], "Yellow")
        self.assertEqual(n.led_colour(False, 48000, None)["name"], "Yellow")
        self.assertEqual(n.led_colour(False, 96000, None)["name"], "White")
        self.assertEqual(n.led_colour(False, 192000, None)["name"], "White")
        self.assertEqual(n.led_colour(True, 0, 128)["name"], "Cyan")
        self.assertEqual(n.led_colour(True, 0, 256)["name"], "Red")

    def test_led_colours_newer_manual_is_an_option(self):
        self.assertEqual(n.led_colour(False, 44100, None, "newer")["name"], "Green")
        self.assertEqual(n.led_colour(False, 96000, None, "newer")["name"], "Green")
        self.assertEqual(n.led_colour(False, 192000, None, "newer")["name"], "Yellow")
        self.assertEqual(n.led_colour(True, 0, 128, "newer")["name"], "Cyan")
        self.assertEqual(n.led_colour(True, 0, 256, "newer")["name"], "Blue")
        with mock.patch.object(n, "LED_SCHEME", "newer"):
            self.assertEqual(n.led_colour(False, 44100, None)["name"], "Green")

    def _firmware_for(self, bcd, product="iFi (by AMR) HD USB Audio", vendor="20b1"):
        root = tempfile.mkdtemp()
        dev = os.path.join(root, "1-2")
        os.makedirs(dev)
        for name, value in (("idVendor", vendor), ("product", product), ("bcdDevice", bcd)):
            with open(os.path.join(dev, name), "w") as f:
                f.write(value + "\n")
        n.FIRMWARE["t"] = 0
        with mock.patch.object(n.glob, "glob", return_value=[dev]):
            return n.dac_firmware()

    def test_firmware_variants(self):
        self.assertEqual(self._firmware_for("076c")["variant"], "c")
        self.assertTrue(self._firmware_for("076c")["upsamples"])
        self.assertEqual(self._firmware_for("076c")["version"], "7.6c")
        self.assertEqual(self._firmware_for("076b")["variant"], "b")
        self.assertEqual(self._firmware_for("0760")["variant"], "standard")

    def test_no_ifi_dac(self):
        self.assertIsNone(self._firmware_for("0100", product="Some Other DAC"))
        self.assertIsNone(self._firmware_for("0100", vendor="1234"))


class BitPerfect(unittest.TestCase):
    def setUp(self):
        self.state = {"status": "play", "artist": "Songs: Ohia", "title": "Farewell Transmission",
                      "album": "Magnolia", "samplerate": "44.1 KHz", "bitdepth": "16 bit"}
        self.dac = {"rate_khz": 48.0, "depth": 24, "label": "48 kHz / 24-bit", "dsd": None,
                    "led": n.led_colour(False, 48000, None)}
        self.clock = [1000.0]
        n.BITPERFECT.update({"key": None, "src": None, "since": 0})
        self.patches = [
            mock.patch.object(n.time, "time", lambda: self.clock[0]),
            mock.patch.object(n.urllib.request, "urlopen",
                              lambda url, timeout=3: FakeResponse(json.dumps(self.state).encode())),
            mock.patch.object(n, "volumio_json", lambda url, timeout=3: {"queue": []}),
            mock.patch.object(n, "read_dac", lambda: self.dac),
            mock.patch.object(n.DISCOGS, "lookup", lambda *a: None),
            mock.patch.object(n.LASTFM, "lookup", lambda *a: None),
            mock.patch.object(n, "dac_firmware", lambda: None),
            mock.patch.object(n, "STATE_MAX_AGE", 0),      # always read the latest simulated state
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def verdict(self):
        return n.get_status("host")["bitperfect"]

    def test_grace_period_hides_a_brief_wrong_reading(self):
        for t in range(0, 3):
            self.clock[0] = 1000 + t
            self.assertIsNone(self.verdict())
        self.state.update(samplerate="48 KHz", bitdepth="24 bit")   # real details arrive
        for t in range(3, 10):
            self.clock[0] = 1000 + t
            self.assertIsNone(self.verdict())
        self.clock[0] = 1000 + 12
        self.assertTrue(self.verdict())

    def settle(self):
        for t in range(0, 8):
            self.clock[0] = 1000 + t
            self.assertIsNone(self.verdict())
        self.clock[0] = 1000 + 9
        return self.verdict()

    def test_real_resampling_still_shows(self):
        # A hi-res source reaching the DAC at CD quality is a real problem
        self.state.update(samplerate="96 KHz", bitdepth="24 bit")
        self.dac.update(rate_khz=44.1, depth=16, label="44.1 kHz / 16-bit")
        self.assertIs(self.settle(), False)

    def dsd_dac(self, multiple):
        return {"rate_khz": None, "depth": 1, "label": "DSD%d" % multiple, "dsd": multiple,
                "led": n.led_colour(True, 0, multiple)}

    def test_dsd_native_at_the_same_rate_is_bit_perfect(self):
        self.state.update(trackType="dsf", samplerate="5.64 MHz", bitdepth="1 bit")
        self.dac = self.dsd_dac(128)
        self.assertIs(self.settle(), True)

    def test_dsd_at_a_different_rate_is_flagged(self):
        self.state.update(trackType="dsf", samplerate="5.64 MHz", bitdepth="1 bit")
        self.dac = self.dsd_dac(64)
        self.assertIs(self.settle(), False)

    def test_dsd_arriving_as_pcm_gets_no_verdict(self):
        # Could be DoP (fine) or a conversion to PCM (not): the page can't tell, so it doesn't claim either
        self.state.update(trackType="dsf", samplerate="2.82 MHz", bitdepth="1 bit")
        self.dac.update(rate_khz=176.4, depth=24, label="176.4 kHz / 24-bit")
        self.assertEqual(self.settle(), "pcm")

    def test_other_rate_changes_still_show(self):
        self.state.update(samplerate="48 KHz", bitdepth="24 bit")
        self.dac.update(rate_khz=96.0, depth=24, label="96 kHz / 24-bit")
        self.assertIs(self.settle(), False)

    def test_cd_quality_report_with_more_at_the_dac_is_unconfirmed(self):
        # Volumio says 44.1/16, the DAC gets 96/24: Volumio's figure is the wrong one
        self.dac.update(rate_khz=96.0, depth=24, label="96 kHz / 24-bit")
        self.assertEqual(self.settle(), "unconfirmed")
        # the same with the rate unchanged but more bits
        self.dac.update(rate_khz=44.1, depth=24, label="44.1 kHz / 24-bit")
        self.assertEqual(self.verdict(), "unconfirmed")


class SourceLabel(unittest.TestCase):
    def test_tidal_connect_reports_a_codec(self):
        state = {"trackType": "tidal", "codec": "flac", "service": "tidalconnect"}
        info = n.source_info(state, 44.1, 16)
        self.assertEqual(info["label"], "FLAC \u00b7 44.1 kHz / 16-bit")
        self.assertEqual(info["format"], "FLAC")

    def test_local_files_use_the_track_type(self):
        self.assertEqual(n.source_info({"trackType": "dsf", "samplerate": "2.82 MHz"}, 2.82, 1)["format"], "DSF")
        self.assertEqual(n.source_info({"trackType": "FLAC"}, 192.0, 24)["label"], "FLAC \u00b7 192 kHz / 24-bit")

    def test_service_names_are_not_formats(self):
        # Tidal played inside Volumio reports only the service name
        for state in ({"trackType": "tidal"}, {"trackType": "tidal", "codec": None}, {"trackType": "webradio"}, {}):
            info = n.source_info(state, 44.1, 16)
            self.assertEqual(info["label"], "44.1 kHz / 16-bit")
            self.assertEqual(info["format"], "")


class DsdSource(unittest.TestCase):
    def test_dsd_rate_is_read_however_volumio_writes_it(self):
        for rate, expected in (("2.82 MHz", 64), ("5.64 MHz", 128), ("11.29 MHz", 256), ("22.58 MHz", 512),
                               ("DSD128", 128), ("DSD 256", 256), ("5644.8 KHz", 128)):
            self.assertEqual(n.dsd_multiple({"trackType": "dsf", "samplerate": rate}), expected, rate)
        self.assertEqual(n.dsd_multiple({"trackType": "dff"}), 0)             # DSD, rate unknown
        self.assertIsNone(n.dsd_multiple({"trackType": "tidal", "samplerate": "192 KHz"}))
        self.assertIsNone(n.dsd_multiple({"codec": "flac", "samplerate": "44.1 KHz"}))

    def test_source_line_for_dsd(self):
        info = n.source_info({"trackType": "dsf", "samplerate": "5.64 MHz", "bitdepth": "1 bit"}, 5.64, 1)
        self.assertEqual(info["label"], "DSF \u00b7 DSD128 (5.6 MHz)")
        self.assertEqual(n.source_info({"trackType": "dsf"}, None, None)["label"], "DSF \u00b7 DSD")


class Scrobbling(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.patch = mock.patch.object(n, "lastfm_signed",
                                       lambda method, params, **kw: self.calls.append((method, params)) or {})
        self.patch.start()
        self.s = n.Scrobbler.__new__(n.Scrobbler)
        self.s.lock = n.threading.Lock()
        self.s.enabled = True
        self.s.creds = {"api_key": "K", "secret": "S"}
        self.s.error = ""
        self.s.error_at = 0
        self.s.last_scrobble = ""
        self.s.last_service = ""
        self.s.skipping = False
        self.s.pending = []
        self.s.track = None

    def tearDown(self):
        self.patch.stop()

    def play(self, title, seconds, duration=246, service="tidal", status="play", start=1000):
        for i in range(0, seconds + 1, 5):
            self.s._tick({"artist": "The Felice Brothers", "title": title, "album": "The Felice Brothers",
                          "duration": duration, "seek": i * 1000, "status": status, "service": service},
                         start + i, 5)
        self.s._flush()
        return [c[0] for c in self.calls]

    def test_scrobbles_after_half_the_track(self):
        self.assertEqual(self.play("Frankie's Gun!", 125), ["track.updateNowPlaying", "track.scrobble"])
        self.assertEqual(self.calls[-1][1]["track[0]"], "Frankie's Gun!")

    def test_not_before_half(self):
        self.assertEqual(self.play("Frankie's Gun!", 100), ["track.updateNowPlaying"])

    def test_tidal_connect_is_skipped(self):
        self.assertEqual(self.play("Run Chicken Run", 200, service="tidalconnect"), [])

    def test_long_track_four_minute_rule(self):
        self.assertIn("track.scrobble", self.play("Long One", 245, duration=900))

    def test_short_tracks_never_scrobble(self):
        self.assertNotIn("track.scrobble", self.play("Intro", 25, duration=25))

    def test_signature_matches_lastfm_spec(self):
        self.patch.stop()
        captured = {}

        def fake_urlopen(req, timeout=10):
            captured["url"] = req.full_url
            captured["data"] = req.data
            return FakeResponse(b"{}")

        with mock.patch.object(n.urllib.request, "urlopen", fake_urlopen):
            n.lastfm_signed("auth.getSession", {"token": "TOK"}, http_post=False, api_key="KEY", secret="SECRET")
        self.patch.start()
        query = urllib.parse.parse_qs(urllib.parse.urlparse(captured["url"]).query)
        import hashlib
        expected = hashlib.md5("api_keyKEYmethodauth.getSessiontokenTOKSECRET".encode()).hexdigest()
        self.assertEqual(query["api_sig"][0], expected)


class IdleScreen(unittest.TestCase):
    def setUp(self):
        self.clock = [10000.0]
        self.patches = [mock.patch.object(n.time, "time", lambda: self.clock[0])]
        for p in self.patches:
            p.start()
        releases = [{"id": i, "title": "Album %d" % i, "year": 2000 + i, "format": "Vinyl, LP",
                     "artists": ["Artist %d" % i], "added": "", "cover": ""} for i in range(1, 6)]
        releases.append({"id": 99, "title": "A CD", "year": 2001, "format": "CD, Album",
                         "artists": ["X"], "added": "", "cover": ""})
        self.old_releases = n.DISCOGS.releases
        n.DISCOGS.releases = releases
        n.IDLE.update({"last_play": self.clock[0], "rid": None, "since": 0, "recent": [], "plays": {}})

    def tearDown(self):
        n.DISCOGS.releases = self.old_releases
        for p in self.patches:
            p.stop()

    def test_waits_two_minutes(self):
        self.clock[0] += 60
        self.assertFalse(n.idle_info({"status": "pause"})["active"])
        self.clock[0] += 70
        self.assertTrue(n.idle_info({"status": "pause"})["active"])

    def test_rotates_without_repeats_and_skips_cds(self):
        self.clock[0] += 130
        seen = {n.idle_info({"status": "stop"})["title"]}
        for _ in range(4):
            self.clock[0] += n.IDLE_ROTATE + 1
            seen.add(n.idle_info({"status": "stop"})["title"])
        self.assertEqual(len(seen), 5)
        self.assertNotIn("A CD", seen)

    def test_playback_ends_it(self):
        self.clock[0] += 130
        self.assertTrue(n.idle_info({"status": "stop"})["active"])
        self.assertFalse(n.idle_info({"status": "play"})["active"])


class Settings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.config = os.path.join(self.dir, "config.json")
        self.session = os.path.join(self.dir, "lastfm_session.json")
        with open(self.config, "w") as f:
            json.dump({"discogs_user": "someone", "discogs_token": "SECRET-TOKEN",
                       "lastfm_user": "someone", "lastfm_api_key": "SECRET-KEY"}, f)
        self.patches = [
            mock.patch.object(n, "CONFIG_FILE", self.config),
            mock.patch.object(n, "LASTFM_SESSION_FILE", self.session),
            mock.patch.object(n, "restart_soon", lambda: None),
        ]
        for p in self.patches:
            p.start()
        if not hasattr(n, "SCROBBLER"):
            n.SCROBBLER = n.Scrobbler()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def save(self, query):
        n.save_settings(urllib.parse.parse_qs(query, keep_blank_values=True))
        with open(self.config) as f:
            return json.load(f)

    def test_page_links_to_the_diagnostics_pages(self):
        page = n.settings_page()
        for link in ("/api/tv", "/api/discogs", "/api/logos", "/api/scrobble", "/api/live", "/api/status"):
            self.assertIn('href="%s"' % link, page)

    def test_last_fm_switch_is_saved_and_shown(self):
        self.assertFalse(self.save("lastfm_user=roughtfish")["lastfm_enabled"])   # box left unticked
        self.assertTrue(self.save("lastfm_enabled=on")["lastfm_enabled"])
        self.assertIn('name="lastfm_enabled"', n.settings_page())

    def test_last_fm_switched_off_stops_everything(self):
        with mock.patch.object(n, "LASTFM_ON", False), mock.patch.object(n, "LASTFM_USER", "someone"), \
                mock.patch.object(n, "LASTFM_KEY", "KEY"), mock.patch.object(n, "LASTFM_SESSION", "SK"):
            scrobbler, watch = n.Scrobbler(), n.ScrobbleWatch()
        self.assertFalse(scrobbler.enabled)
        self.assertEqual(scrobbler.status, "Off")
        self.assertFalse(watch.enabled)

    def test_band_logo_and_auto_launch_settings_are_saved(self):
        cfg = self.save("tv_auto_launch=on&tv_auto_launch_gap=30&logo_skip_artists=Coldplay%2C+Pink+Floyd")
        self.assertFalse(cfg["band_logos"])                 # box left unticked
        self.assertEqual(cfg["tv_auto_launch_gap"], 30)
        self.assertEqual(cfg["logo_skip_artists"], "Coldplay, Pink Floyd")
        cfg = self.save("band_logos=on&tv_auto_launch_gap=nonsense")
        self.assertTrue(cfg["band_logos"])
        self.assertEqual(cfg["tv_auto_launch_gap"], 120)

    def test_logo_position_is_saved_and_checked(self):
        cfg = self.save("logo_mode=instead&logo_keep_name_artists=Foo+Fighters")
        self.assertEqual(cfg["logo_mode"], "instead")
        self.assertEqual(cfg["logo_keep_name_artists"], "Foo Fighters")
        self.assertEqual(self.save("logo_mode=sideways")["logo_mode"], "beside")
        self.assertIn('value="instead"', n.settings_page())

    def test_page_never_shows_secrets(self):
        page = n.settings_page()
        self.assertNotIn("SECRET-TOKEN", page)
        self.assertNotIn("SECRET-KEY", page)
        self.assertIn(n.VERSION, page)

    def test_blank_keeps_and_remove_clears(self):
        cfg = self.save("discogs_user=someone&discogs_token=&lastfm_user=someone&lastfm_api_key="
                        "&lastfm_api_key_clear=on&currency=USD&refresh_seconds=8")
        self.assertEqual(cfg["discogs_token"], "SECRET-TOKEN")
        self.assertEqual(cfg["lastfm_api_key"], "")
        self.assertEqual(cfg["currency"], "USD")
        self.assertEqual(cfg["refresh_seconds"], 8)

    def test_bad_values_are_corrected(self):
        cfg = self.save("currency=XXX&refresh_seconds=500")
        self.assertEqual(cfg["currency"], "GBP")
        self.assertEqual(cfg["refresh_seconds"], 60)

    def test_cover_style_settings(self):
        cfg = self.save("currency=GBP&refresh_seconds=5&cover_style=pixel&pixel_blocks=16&vinyl_when_owned=on")
        self.assertEqual((cfg["cover_style"], cfg["pixel_blocks"], cfg["vinyl_when_owned"]), ("pixel", 16, True))
        cfg = self.save("currency=GBP&refresh_seconds=5&cover_style=hologram&pixel_blocks=500")
        self.assertEqual((cfg["cover_style"], cfg["pixel_blocks"], cfg["vinyl_when_owned"]), ("normal", 96, False))
        cfg = self.save("currency=GBP&refresh_seconds=5&cover_style=vinyl&pixel_blocks=big")
        self.assertEqual((cfg["cover_style"], cfg["pixel_blocks"]), ("vinyl", 32))
        page = n.settings_page()
        self.assertIn('name="cover_style"', page)
        self.assertIn("Spinning vinyl", page)

    def test_removed_full_screen_style_falls_back_to_normal(self):
        self.assertNotIn("fullscreen", n.COVER_STYLES)
        self.assertEqual(self.save("currency=GBP&refresh_seconds=5&cover_style=fullscreen")["cover_style"], "normal")

    def test_every_cover_style_can_be_saved(self):
        for style in n.COVER_STYLES:
            self.assertEqual(self.save("currency=GBP&refresh_seconds=5&cover_style=" + style)["cover_style"], style)
        self.assertTrue(self.save("currency=GBP&refresh_seconds=5&pixel_gap=on")["pixel_gap"])
        self.assertFalse(self.save("currency=GBP&refresh_seconds=5")["pixel_gap"])

    def test_screen_off_setting(self):
        self.assertEqual(self.save("currency=GBP&refresh_seconds=5&tv_screen_off_minutes=30")["tv_screen_off_minutes"], 30)
        self.assertEqual(self.save("currency=GBP&refresh_seconds=5&tv_screen_off_minutes=999")["tv_screen_off_minutes"], 240)
        self.assertEqual(self.save("currency=GBP&refresh_seconds=5&tv_screen_off_minutes=later")["tv_screen_off_minutes"], 15)
        self.assertIn('name="tv_screen_off_minutes"', n.settings_page())

    def test_led_scheme_setting(self):
        self.assertEqual(self.save("currency=GBP&refresh_seconds=5&zen_led_scheme=newer")["zen_led_scheme"], "newer")
        self.assertEqual(self.save("currency=GBP&refresh_seconds=5&zen_led_scheme=older")["zen_led_scheme"], "older")
        self.assertEqual(self.save("currency=GBP&refresh_seconds=5&zen_led_scheme=rainbow")["zen_led_scheme"], "older")
        self.assertIn('name="zen_led_scheme"', n.settings_page())

    def test_buy_qr_setting_is_off_by_default(self):
        self.assertFalse(self.save("currency=GBP&refresh_seconds=5")["buy_qr"])
        self.assertTrue(self.save("currency=GBP&refresh_seconds=5&buy_qr=on")["buy_qr"])
        self.assertIn('name="buy_qr"', n.settings_page())

    def test_update_check_setting(self):
        self.assertTrue(self.save("currency=GBP&refresh_seconds=5&update_check=on")["update_check"])
        self.assertFalse(self.save("currency=GBP&refresh_seconds=5")["update_check"])
        self.assertIn('name="update_check"', n.settings_page())

    def test_scrobble_message_settings(self):
        cfg = self.save("currency=GBP&refresh_seconds=5&toast_seconds=12&toast_until_next=on")
        self.assertEqual(cfg["toast_seconds"], 12)
        self.assertTrue(cfg["toast_until_next"])
        cfg = self.save("currency=GBP&refresh_seconds=5&toast_seconds=200")
        self.assertEqual(cfg["toast_seconds"], 60)
        self.assertFalse(cfg["toast_until_next"])
        cfg = self.save("currency=GBP&refresh_seconds=5&toast_seconds=soon")
        self.assertEqual(cfg["toast_seconds"], 8)
        cfg = self.save("currency=GBP&refresh_seconds=5&toast_seconds=0")
        self.assertEqual(cfg["toast_seconds"], 0)
        self.assertIn('name="toast_seconds"', n.settings_page())

    def test_disconnect_removes_session_file(self):
        with open(self.session, "w") as f:
            json.dump({"session_key": "SK", "user": "someone", "api_key": "K", "secret": "S"}, f)
        self.save("lastfm_disconnect=on&currency=GBP&refresh_seconds=5")
        self.assertFalse(os.path.exists(self.session))


class Backup(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        files = {"config": os.path.join(self.dir, "config.json"),
                 "session": os.path.join(self.dir, "lastfm_session.json"),
                 "tv": os.path.join(self.dir, "lgtv_key.json")}
        self.files = files
        with open(files["config"], "w") as f:
            json.dump({"discogs_user": "someone", "discogs_token": "TOKEN", "lastfm_api_key": "KEY",
                       "lastfm_secret": "SECRET", "cover_style": "vinyl"}, f)
        with open(files["session"], "w") as f:
            json.dump({"session_key": "SK", "user": "someone", "api_key": "KEY", "secret": "SECRET"}, f)
        with open(files["tv"], "w") as f:
            json.dump({"client_key": "TVKEY"}, f)
        self.patches = [mock.patch.object(n, "CONFIG_FILE", files["config"]),
                        mock.patch.object(n, "LASTFM_SESSION_FILE", files["session"]),
                        mock.patch.object(n, "TV_KEY_FILE", files["tv"]),
                        mock.patch.object(n, "restart_soon", lambda: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_backup_without_keys_leaves_out_the_fanart_key(self):
        with open(self.files["config"]) as f:
            cfg = json.load(f)
        cfg["fanart_api_key"] = "FANARTKEY"
        with open(self.files["config"], "w") as f:
            json.dump(cfg, f)
        self.assertNotIn("FANARTKEY", json.dumps(n.make_backup(False)))
        self.assertIn("FANARTKEY", json.dumps(n.make_backup(True)))

    def test_backup_without_keys_has_no_secrets(self):
        text = json.dumps(n.make_backup(False))
        for secret in ("TOKEN", "KEY", "SECRET", "SK", "TVKEY"):
            self.assertNotIn('"%s"' % secret, text)
        self.assertIn("vinyl", text)

    def test_full_restore_after_a_wipe(self):
        backup = json.dumps(n.make_backup(True))
        for path in self.files.values():
            os.remove(path)
        with open(self.files["config"], "w") as f:
            f.write("{}")
        message = n.restore_backup(backup)
        self.assertIn("Last.fm connection", message)
        self.assertIn("TV pairing", message)
        with open(self.files["config"]) as f:
            self.assertEqual(json.load(f)["discogs_token"], "TOKEN")
        self.assertTrue(os.path.exists(self.files["session"]))
        self.assertTrue(os.path.exists(self.files["tv"]))

    def test_restore_without_keys_keeps_saved_keys(self):
        backup = json.dumps(n.make_backup(False))
        n.restore_backup(backup)
        with open(self.files["config"]) as f:
            self.assertEqual(json.load(f)["lastfm_secret"], "SECRET")

    def test_bad_files_are_rejected(self):
        for bad in ('{"hello": 1}', "not json", "x" * (n.MAX_BACKUP_BYTES + 1)):
            with self.assertRaises(ValueError):
                n.restore_backup(bad)


class Health(unittest.TestCase):
    def test_problems_are_reported_and_expire(self):
        if not hasattr(n, "SCROBBLER"):
            n.SCROBBLER = n.Scrobbler()
        now = time.time()
        with mock.patch.object(n.DISCOGS, "user", "someone"), \
                mock.patch.object(n.DISCOGS, "releases", [{"id": 1}]), \
                mock.patch.object(n.DISCOGS, "coll_failed_at", now):
            self.assertIn("Discogs: can't load your collection", n.health()["problems"])
        with mock.patch.object(n.DISCOGS, "user", "someone"), \
                mock.patch.object(n.DISCOGS, "releases", [{"id": 1}]), \
                mock.patch.object(n.DISCOGS, "coll_failed_at", now - 3600):
            self.assertNotIn("Discogs: can't load your collection", n.health()["problems"])


class ScrobbleConfirmations(unittest.TestCase):
    def setUp(self):
        self.source = mock.patch.object(n, "DATA_SOURCE", "lastfm")
        self.source.start()
        if not hasattr(n, "SCROBBLER"):
            n.SCROBBLER = n.Scrobbler()
        self.patch = mock.patch.object(n.SCROBBLER, "enabled", True)
        self.patch.start()
        w = n.ScrobbleWatch.__new__(n.ScrobbleWatch)
        w.lock = n.threading.Lock()
        w.current, w.pending, w.seen = None, [], set()
        w.event_id, w.last_event, w.misses, w.miss_service, w.error, w.enabled = 0, None, 0, "", "", True
        self.w = w

    def tearDown(self):
        self.patch.stop()
        self.source.stop()

    def play(self, title, seconds, start, service="tidalconnect", duration=300):
        for i in range(0, seconds + 1, 5):
            self.w._follow({"artist": "Songs: Ohia", "title": title, "album": "A", "duration": duration,
                            "seek": i * 1000, "status": "play", "service": service}, start + i, 5)
        return start + seconds

    def test_tidal_connect_scrobble_is_confirmed(self):
        end = self.play("Farewell Transmission", 200, 1000)
        self.w._finish(end)
        self.w._check([{"uts": 1000, "title": "Farewell Transmission", "artist": "Songs: Ohia"}], end + 60)
        self.assertEqual(self.w.last_event["by"], "Tidal")

    def test_volumio_playback_says_volumio(self):
        self.play("Frankie's Gun!", 160, 5000, service="tidal")
        self.w._check([{"uts": 5000, "title": "Frankie's Gun!", "artist": "Songs: Ohia"}], 5165)
        self.assertEqual(self.w.last_event["by"], "Volumio")

    def test_three_misses_warn_and_a_confirmation_clears(self):
        t = 20000
        for k in range(3):
            t = self.play("Song %d" % k, 200, t) + 1
        self.w._finish(t)
        self.w._expire(t + n.ScrobbleWatch.WAIT + 1)
        self.assertIn("Tidal Connect", self.w.problem())
        end = self.play("Good One", 200, t + 500)
        self.w._check([{"uts": t + 500, "title": "Good One", "artist": "Songs: Ohia"}], end)
        self.assertEqual(self.w.problem(), "")

    def test_skipped_tracks_are_not_missed(self):
        end = self.play("Skipped", 30, 9000)
        self.w._finish(end)
        self.w._expire(end + n.ScrobbleWatch.WAIT + 1)
        self.assertEqual(self.w.misses, 0)

    def test_same_track_is_not_announced_twice(self):
        end = self.play("Running on Empty", 200, 1000)
        self.w._check([{"uts": 1000, "title": "Running on Empty", "artist": "Songs: Ohia"}], end)
        self.w.current = None
        end2 = self.play("Running on Empty", 200, 1003)
        self.w._check([{"uts": 1003, "title": "Running on Empty", "artist": "Songs: Ohia"}], end2)
        self.assertEqual(self.w.last_event["id"], 1)

    def test_old_scrobbles_are_ignored(self):
        self.play("Again", 200, 40000)
        self.w._check([{"uts": 30000, "title": "Again", "artist": "Songs: Ohia"}], 40205)
        self.assertIsNone(self.w.last_event)


class SharedVolumioState(unittest.TestCase):
    def test_many_readers_share_one_request(self):
        calls = []
        clock = [5000.0]
        v = n.VolumioState()
        body = json.dumps({"status": "play", "title": "A"}).encode()
        with mock.patch.object(n.urllib.request, "urlopen",
                               lambda url, timeout=3: calls.append(url) or FakeResponse(body)), \
                mock.patch.object(n.time, "time", lambda: clock[0]):
            for _ in range(4):               # TV page, laptop page, scrobbler, watcher
                self.assertEqual(v.get()["title"], "A")
            self.assertEqual(len(calls), 1)
            clock[0] += n.STATE_MAX_AGE + 1  # the copy is now too old, so ask again
            v.get()
            self.assertEqual(len(calls), 2)

    def test_clock_going_backwards_does_not_keep_old_state(self):
        calls = []
        clock = [5000.0]
        v = n.VolumioState()
        body = json.dumps({"status": "play", "title": "A"}).encode()
        with mock.patch.object(n.urllib.request, "urlopen",
                               lambda url, timeout=3: calls.append(url) or FakeResponse(body)), \
                mock.patch.object(n.time, "time", lambda: clock[0]):
            v.get()
            clock[0] -= 3600                 # e.g. a time sync after start-up
            v.get()
            self.assertEqual(len(calls), 2)

    def test_volumio_down_is_reported(self):
        def down(url, timeout=3):
            raise OSError("connection refused")
        v = n.VolumioState()
        with mock.patch.object(n.urllib.request, "urlopen", down):
            with self.assertRaises(OSError):
                v.get()


class FailedLookups(unittest.TestCase):
    """A network failure must not be remembered as an answer."""

    @staticmethod
    def _down(*a, **k):
        raise OSError("network down")

    def discogs(self):
        d = n.Discogs("", "")
        d.prices, d.buy = {}, {}
        d._get = self._down
        d._save = lambda *a: None
        return d

    def test_names_keep_their_letters(self):
        self.assertEqual(n.norm("Beyonc\u00e9"), n.norm("Beyonce"))
        self.assertEqual(n.norm("M\u00f8"), "mo")
        self.assertTrue(n.norm("\u5742\u672c\u9f8d\u4e00"))
        self.assertNotEqual(n.norm("\u304b"), n.norm("\u304c"))

    def test_price_failures(self):
        d = self.discogs()
        with mock.patch.object(n.time, "sleep"):
            d._fetch_prices(1, 0)
            d._fetch_buy(("a|b", "A", "B"), 0)
        self.assertEqual(d._price_text(1), "Couldn't check prices just now")
        self.assertEqual(d._buy_text("A", "B"), "Couldn't check prices just now")
        d.prices[2] = {"t": 0, "lowest": "x", "for_sale": 3, "vgplus": ""}
        with mock.patch.object(n.time, "sleep"):
            d._fetch_prices(2, 0)
        self.assertEqual(d.prices[2]["for_sale"], 3)

    def test_not_queued_while_running(self):
        d = self.discogs()
        d.busy = ("price", 7)
        d._price_text(7)
        self.assertEqual(d.price_queue, [])

    def test_logo_download_failure_is_not_cached(self):
        b = n.BandLogos("key")
        b.cache = {}
        b._save_cache = lambda: None
        b._resolve_artist = lambda a: ("id", a)
        b._find_wikidata_logo = lambda a: None
        b._find_logo_urls = lambda m: ["http://example.invalid/logo.png"]
        b._download = self._down
        b._fetch("Band", "band")
        self.assertNotIn("band", b.cache)
        self.assertIn("band", b.retry_after)

    def test_page_poll_does_not_wait_for_tv_connection(self):
        with n.TV.conn_lock:
            worker = threading.Thread(target=n.TV.seen, args=("10.0.0.9", "Web0S"), daemon=True)
            worker.start()
            worker.join(1)
            self.assertFalse(worker.is_alive())

    def test_on_this_day_retries(self):
        with mock.patch.dict(n.ON_THIS_DAY, {"date": "", "entry": None, "retry_at": 0}), \
                mock.patch.object(n, "DATA_SOURCE", "koito"), \
                mock.patch.object(n.KOITO, "day_tracks", self._down):
            n._fetch_on_this_day()
            self.assertEqual(n.ON_THIS_DAY["date"], "")
            self.assertGreater(n.ON_THIS_DAY["retry_at"], 0)


class LiveUpdates(unittest.TestCase):
    def test_packets_from_both_protocol_versions(self):
        self.assertEqual(n.parse_eio('0{"sid":"a","pingInterval":25000}')[0], "open")
        self.assertEqual(n.parse_eio('0{"sid":"a","pingInterval":25000}')[2]["pingInterval"], 25000)
        self.assertEqual(n.parse_eio("2")[0], "ping")
        self.assertEqual(n.parse_eio("3")[0], "pong")
        self.assertEqual(n.parse_eio("40")[0], "connect")               # socket.io v2
        self.assertEqual(n.parse_eio('40{"sid":"b"}')[0], "connect")     # socket.io v4
        self.assertEqual(n.parse_eio("41")[0], "disconnect")
        kind, name, data = n.parse_eio('42["pushState",{"title":"A"}]')
        self.assertEqual((kind, name, data), ("event", "pushState", {"title": "A"}))
        self.assertEqual(n.parse_eio('4213["pushState",{"title":"B"}]')[2], {"title": "B"})   # with an ack id
        self.assertEqual(n.parse_eio("42not json")[0], "other")

    def test_pushed_state_is_shared_and_announced(self):
        v = n.VolumioState()
        before = n.CHANGES["n"]
        v.pushed({"status": "play", "title": "Pushed"})
        self.assertEqual(n.CHANGES["n"], before + 1)
        with mock.patch.object(n.LIVE, "connected", True), \
                mock.patch.object(n.urllib.request, "urlopen", side_effect=AssertionError("should not ask")):
            self.assertEqual(v.get()["title"], "Pushed")      # no request while live and recent

    def test_position_allows_for_the_age_of_the_report(self):
        v = n.VolumioState()
        clock = [1000.0]
        with mock.patch.object(n.time, "time", lambda: clock[0]):
            v.pushed({"status": "play", "title": "A", "seek": 30000, "duration": 100})
            state = v.state
            clock[0] += 7
            self.assertEqual(v.position(state), 37000)            # 7 seconds later
            state["status"] = "pause"
            self.assertEqual(v.position(state), 30000)            # paused: no time added
            state["status"], clock[0] = "play", clock[0] + 90
            self.assertEqual(v.position(state), 100000)           # never beyond the track's end
            clock[0] += 300
            self.assertEqual(v.position(state), 30000)            # too old to guess from: left as reported

    def test_new_track_is_checked_again_once_settled(self):
        v = n.VolumioState()
        timers = []
        class FakeTimer:
            def __init__(self, delay, fn):
                timers.append(delay)
                self.daemon = True
            def start(self):
                pass
        with mock.patch.object(n.threading, "Timer", FakeTimer):
            v.pushed({"status": "play", "title": "A", "seek": 1000})
            v.pushed({"status": "play", "title": "A", "seek": 5000})     # same track: no re-check
            self.assertEqual(timers, [])
            v.pushed({"status": "play", "title": "B", "seek": 5000})     # new track, old position
            self.assertEqual(timers, list(n.RECHECK_AFTER))

    def test_regular_checks_announce_only_real_changes(self):
        v = n.VolumioState()
        body = [json.dumps({"status": "play", "title": "A", "seek": 1000}).encode()]
        with mock.patch.object(n.urllib.request, "urlopen", lambda url, timeout=3: FakeResponse(body[0])):
            v._fetch()
            start = n.CHANGES["n"]
            body[0] = json.dumps({"status": "play", "title": "A", "seek": 4000}).encode()   # only the position moved
            v._fetch()
            self.assertEqual(n.CHANGES["n"], start)
            body[0] = json.dumps({"status": "play", "title": "B", "seek": 0}).encode()      # a new track
            v._fetch()
            self.assertEqual(n.CHANGES["n"], start + 1)


class StuckVolumio(unittest.TestCase):
    def run_steps(self, steps):
        w, t, out = n.StaleWatch(), 1000.0, []
        for secs, status, running, title in steps:
            end = t + secs
            while t < end:
                w.check({"status": status, "artist": "X", "title": title}, running, t)
                t += 5
            out.append(w.problem(t))
        return out

    def test_no_false_alarms(self):
        self.assertEqual(self.run_steps([(120, "play", True, "A"), (60, "pause", False, "A"),
                                         (10, "play", False, "B"), (120, "play", True, "B")]), ["", "", "", ""])

    def test_pressing_previous_once_is_fine(self):
        steps = [(5, "play", True, t) for t in ("A", "B", "A")] + [(60, "play", True, "A")]
        self.assertTrue(all(p == "" for p in self.run_steps(steps)))

    def test_mismatches_warn_after_30_seconds_and_clear(self):
        out = self.run_steps([(20, "play", False, "A"), (20, "play", False, "A"), (20, "play", True, "A")])
        self.assertEqual(out[0], "")
        self.assertIn("nothing is reaching the DAC", out[1])
        self.assertEqual(out[2], "")
        out = self.run_steps([(40, "stop", True, "A")])
        self.assertIn("look stuck", out[0])

    def test_flipping_tracks(self):
        out = self.run_steps([(5, "play", True, t) for t in ("A", "B", "A", "B", "A")] + [(150, "play", True, "A")])
        self.assertIn("flipping", out[4])
        self.assertEqual(out[5], "")

    def test_restart_needs_the_live_connection(self):
        live = n.VolumioLive()
        with self.assertRaises(IOError):
            live.command("reboot")
        sent = []
        live.connected = True
        live.ws = type("FakeWS", (), {"send": lambda self, text: sent.append(text)})()
        live.command("reboot")
        self.assertEqual(sent, ['42["reboot"]'])


class UpdateNotice(unittest.TestCase):
    CHANGELOG = """# Changelog

## 2.1.0 (1 October 2026)

### Added

- **Similar artists** from Last.fm, shown on the idle screen. More details here.
- A second change

## 2.0.0 (30 September 2026)

- Older change
"""

    def test_reads_the_newest_version_and_notes(self):
        version, notes = n.parse_changelog(self.CHANGELOG)
        self.assertEqual(version, "2.1.0")
        self.assertEqual(notes, ["Similar artists from Last.fm, shown on the idle screen.", "A second change"])

    def test_version_comparison_is_numeric(self):
        self.assertGreater(n.version_tuple("1.10.0"), n.version_tuple("1.9.0"))
        self.assertEqual(n.version_tuple("rubbish"), (0,))

    def test_notice_only_for_newer_versions(self):
        u = n.UpdateCheck()
        body = self.CHANGELOG.encode()
        with mock.patch.object(n.urllib.request, "urlopen", lambda req, timeout=10: FakeResponse(body)):
            u.check()
        with mock.patch.object(n, "VERSION", "2.0.0"):
            self.assertTrue(u.available())
        with mock.patch.object(n, "VERSION", "2.1.0"):
            self.assertFalse(u.available())

    def test_offline_shows_no_notice(self):
        u = n.UpdateCheck()
        def down(req, timeout=10):
            raise OSError("no network")
        with mock.patch.object(n.urllib.request, "urlopen", down):
            u.check()
        self.assertTrue(u.error)
        self.assertFalse(u.available())


class BuyQrCode(unittest.TestCase):
    URL = "https://www.discogs.com/sell/release/1234567?sort=price%2Casc"

    def test_qr_structure(self):
        m = n.qr_matrix(self.URL)
        size = len(m)
        self.assertEqual(size, 33)                           # version 4 for a Discogs link
        for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):  # the three corner squares
            self.assertTrue(m[cy][cx])
            self.assertFalse(m[cy][cx + 2])
            self.assertTrue(m[cy][cx + 3])
        self.assertEqual([m[6][x] for x in range(8, size - 8)],
                         [x % 2 == 0 for x in range(8, size - 8)])   # timing pattern
        self.assertTrue(m[size - 8][8])                      # the always-dark module

    def test_too_long_and_cached(self):
        self.assertIsNone(n.qr_matrix("x" * 200))
        self.assertEqual(n.qr_svg("x" * 200), "")
        self.assertIs(n.qr_svg(self.URL), n.qr_svg(self.URL))

    def test_only_when_switched_on_and_not_owned(self):
        state = {"status": "play", "artist": "Gin Blossoms", "album": "Congratulations", "title": "Hey Jealousy"}
        link = {"url": self.URL, "price": "\u00a318.50"}
        with mock.patch.object(n.DISCOGS, "buy_link", lambda *a: link), \
                mock.patch.object(n.DISCOGS, "lookup", lambda *a: {"level": "notowned"}):
            with mock.patch.object(n, "BUY_QR", False):
                self.assertIsNone(n.buy_qr(state))           # off by default
            with mock.patch.object(n, "BUY_QR", True):
                self.assertEqual(n.buy_qr(state)["price"], "\u00a318.50")
                self.assertIsNone(n.buy_qr(dict(state, status="pause")))
                with mock.patch.object(n.DISCOGS, "lookup", lambda *a: {"level": "track"}):
                    self.assertIsNone(n.buy_qr(state))       # owned: no code


class UpNext(unittest.TestCase):
    def test_queue_only_fetched_when_the_track_changes(self):
        calls = []
        queue = {"queue": [{"name": "A", "artist": "X"}, {"name": "B", "artist": "X"}, {"name": "C", "artist": "X"}]}
        clock = [1000.0]
        n.UPNEXT.update({"key": None, "t": 0, "result": None})
        with mock.patch.object(n, "volumio_json", lambda url, timeout=3: calls.append(url) or queue), \
                mock.patch.object(n.time, "time", lambda: clock[0]):
            state = {"artist": "X", "title": "A", "album": "", "position": 0}
            for i in range(20):                      # 20 page updates, 5 seconds apart
                clock[0] += 5
                self.assertEqual(n.up_next(state)["tracks"][0]["title"], "B")
            self.assertEqual(len(calls), 1)
            state = {"artist": "X", "title": "B", "album": "", "position": 1}   # next track
            self.assertEqual(n.up_next(state)["tracks"][0]["title"], "C")
            self.assertEqual(len(calls), 2)
            clock[0] += n.UPNEXT_REFRESH + 1         # queue re-checked now and then
            n.up_next(state)
            self.assertEqual(len(calls), 3)

    def test_shuffle_needs_no_queue(self):
        with mock.patch.object(n, "volumio_json", side_effect=AssertionError("should not fetch")):
            self.assertTrue(n.up_next({"random": True})["shuffle"])


class TvScreen(unittest.TestCase):
    def setUp(self):
        self.tv = n.LGTV.__new__(n.LGTV)
        self.tv.lock = n.threading.Lock()
        self.tv.conn_lock = n.threading.Lock()
        self.tv.ip, self.tv.key, self.tv.status, self.tv.error, self.tv.last_ok = "10.0.0.9", "K", "", "", ""
        self.tv.last_play, self.tv.screen_off, self.tv.screen_off_at = 0, False, 0
        self.tv.screen_status, self.tv.screen_error, self.tv.screen_uri = "On", "", 0
        self.tv._was_playing, self.tv.launch_error, self.tv.last_launch = False, "", ""
        self.calls = []
        self.tv.screen = lambda on: self.calls.append("on" if on else "off")
        self.tv.nudge = lambda: self.calls.append("nudge")
        self.patches = [mock.patch.object(n, "TV_ENABLED", True), mock.patch.object(n, "TV_SCREEN_OFF_MIN", 15),
                        mock.patch.object(n, "TV_ONLY_PLAYING", True),
                        mock.patch.object(n, "TV_AUTO_LAUNCH", False)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def tick(self, minutes, playing, page_open=True):
        now = 100000 + minutes * 60
        self.tv.last_seen = now if page_open else 0
        self.tv._tick(now, playing, 0)

    def test_screen_off_after_idle_and_back_on_with_music(self):
        self.tick(0, True)
        self.tick(10, False)
        self.assertNotIn("off", self.calls)
        self.tick(16, False)
        self.assertIn("off", self.calls)
        self.calls.clear()
        self.tick(17, False)
        self.assertEqual(self.calls, [])            # no nudges while the screen is off
        self.tick(18, True)
        self.assertEqual(self.calls[0], "on")

    def test_not_off_when_the_tv_is_showing_something_else(self):
        self.tick(0, True)
        self.tick(30, False, page_open=False)
        self.assertNotIn("off", self.calls)

    def test_asks_the_tv_for_the_permissions_screen_control_needs(self):
        for perms in (n.TV_MANIFEST["permissions"], n.TV_MANIFEST["signed"]["permissions"]):
            for needed in ("CONTROL_POWER", "CONTROL_TV_SCREEN", "WRITE_NOTIFICATION_ALERT"):
                self.assertIn(needed, perms)

    def test_zero_minutes_means_never(self):
        with mock.patch.object(n, "TV_SCREEN_OFF_MIN", 0):
            self.tick(0, True)
            self.tick(120, False)
        self.assertNotIn("off", self.calls)


class TvScreenCommands(unittest.TestCase):
    """The TV refuses direct screen commands, so the notification route is used."""

    class FakeSocket:
        def __init__(self):
            self.sent, self.replies = [], []

        def send(self, text):
            m = json.loads(text)
            self.sent.append(m["uri"])
            if m["uri"].endswith("createAlert"):
                reply = {"type": "response", "id": m["id"], "payload": {"returnValue": True, "alertId": "a1"}}
            elif m["uri"].endswith("closeAlert"):
                reply = {"type": "response", "id": m["id"], "payload": {"returnValue": True}}
            else:
                reply = {"type": "error", "id": m["id"], "error": "404 no such service or method"}
            self.replies.append(json.dumps(reply))

        def recv(self):
            return self.replies.pop(0)

        def close(self):
            pass

    def test_falls_back_to_the_notification_route_and_remembers_it(self):
        tv = n.LGTV.__new__(n.LGTV)
        tv.lock, tv.conn_lock, tv._ws, tv._ws_url = n.threading.Lock(), n.threading.Lock(), None, None
        tv.screen_uri, tv.screen_method = 0, ""
        sock = self.FakeSocket()
        tv._connect = lambda: (sock, "ws://tv")
        self.assertTrue(tv.screen(False))
        self.assertEqual(tv.screen_method, "notification workaround")
        self.assertEqual(sock.sent[-2:], ["ssap://system.notifications/createAlert",
                                          "ssap://system.notifications/closeAlert"])
        sock.sent.clear()
        tv.screen(True)                               # next time it goes straight there
        self.assertEqual(sock.sent[0], "ssap://system.notifications/createAlert")

    def test_all_routes_refused_gives_a_clear_error(self):
        tv = n.LGTV.__new__(n.LGTV)
        tv.lock, tv.conn_lock, tv._ws, tv._ws_url = n.threading.Lock(), n.threading.Lock(), None, None
        tv.screen_uri, tv.screen_method = 0, ""
        sock = self.FakeSocket()
        sock_send = sock.send

        def refuse_everything(text):
            m = json.loads(text)
            sock.sent.append(m["uri"])
            sock.replies.append(json.dumps({"type": "error", "id": m["id"], "error": "401 insufficient permissions"}))
        sock.send = refuse_everything
        tv._connect = lambda: (sock, "ws://tv")
        with self.assertRaises(IOError) as ctx:
            tv.screen(False)
        self.assertIn("401 insufficient permissions", str(ctx.exception))


class TvConnectionErrors(unittest.TestCase):
    def test_error_gives_the_reason_for_both_routes(self):
        tv = n.LGTV.__new__(n.LGTV)
        tv.ip, tv.key = "10.0.0.9", "K"

        def refuse(url):
            raise OSError("certificate problem" if url.startswith("wss") else "Connection reset by peer")
        with mock.patch.object(n, "WebSocket", refuse):
            with self.assertRaises(IOError) as ctx:
                tv._connect()
        self.assertIn("secure, port 3001: certificate problem", str(ctx.exception))
        self.assertIn("plain, port 3000: Connection reset by peer", str(ctx.exception))


class Page(unittest.TestCase):
    def test_progress_bar_judges_movement_on_volumios_own_figure(self):
        self.assertIn("seek_raw", n.PAGE)
        self.assertIn("var reportMoved = raw !== pos.lastReported;", n.PAGE)

    def test_scrobble_message_sits_in_front_of_the_cover(self):
        rule = re.search(r"#toast \{[^}]*\}", n.PAGE).group(0)
        self.assertIn("z-index", rule)

    def test_shuffle_strip_names_the_connect_app(self):
        self.assertIn("'Tidal Connect'", n.PAGE)
        self.assertIn("'Spotify Connect'", n.PAGE)
        self.assertIn("(s.service || '')", n.PAGE)        # rebuilt when the service changes

    def test_page_shows_the_dsd_as_pcm_badge(self):
        self.assertIn("'DSD sent as PCM'", n.PAGE)

    def test_page_has_its_parts(self):
        for part in ('id="favicon"', 'id="health"', 'id="idleinfo"', 'id="progress"', 'id="upnext"', 'id="toast"',
                     'id="artpixel"', 'id="record"', 'id="cd"', 'id="cassette"', 'startLive();', 'id="buyqr"'):
            self.assertIn(part, n.PAGE)
        self.assertIsNotNone(re.search(r"<script>.*</script>", n.PAGE, re.S))

    def test_page_has_the_version_marker_and_reloads_after_an_update(self):
        self.assertIn('id="ver"', n.PAGE)
        self.assertIn("checkVersion(s.build);", n.PAGE)
        self.assertIn('id="logo"', n.PAGE)

    def test_up_next_slides_when_it_does_not_fit(self):
        self.assertIn("function upNextScroll()", n.PAGE)
        self.assertIn("if (shift <= 2) { return; }", n.PAGE)          # a list that fits stays still
        self.assertIn("iterations: Infinity", n.PAGE)
        self.assertNotIn("text-overflow: ellipsis; opacity: 0.75", n.PAGE)

    def test_page_can_show_the_logo_in_place_of_the_name(self):
        self.assertIn("#artistrow.logoonly #artist { display: none; }", n.PAGE)
        self.assertIn("artistRow.classList.toggle('logoonly', pendingOnly);", n.PAGE)
        self.assertIn("artistRow.classList.remove('logoonly');", n.PAGE)      # the name comes back


class LastFmErrors(unittest.TestCase):
    def refuse(self, body):
        def urlopen(req, timeout=10):
            raise n.urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(body))
        return mock.patch.object(n.urllib.request, "urlopen", urlopen)

    def test_last_fm_reason_replaces_forbidden(self):
        body = b'{"message":"Pro Required - The owner of this API key must have an active Pro subscription","error":33}'
        with self.refuse(body), self.assertRaises(n.urllib.error.HTTPError) as ctx:
            n.lastfm_get("https://ws.audioscrobbler.com/2.0/?method=x")
        self.assertEqual(ctx.exception.code, 403)
        self.assertIn("Pro Required", str(ctx.exception))
        self.assertIn("Last.fm error 33", str(ctx.exception))

    def test_a_reply_without_a_reason_keeps_the_plain_error(self):
        with self.refuse(b"<html>nope</html>"), self.assertRaises(n.urllib.error.HTTPError) as ctx:
            n.lastfm_get("https://ws.audioscrobbler.com/2.0/?method=x")
        self.assertIn("Forbidden", str(ctx.exception))


class VinylFormats(unittest.TestCase):
    def test_box_set_with_vinyl_inside_counts(self):
        self.assertTrue(n.is_vinyl({"format": "Box Set", "all_formats": "Box Set, Vinyl, LP, Album"}))

    def test_cd_does_not_count(self):
        self.assertFalse(n.is_vinyl({"format": "CD, Album", "all_formats": "CD, Album"}))

    def test_older_cached_entries_use_the_first_format(self):
        self.assertTrue(n.is_vinyl({"format": "Vinyl, LP"}))
        self.assertFalse(n.is_vinyl({"format": "Box Set"}))


class TvAutoLaunch(unittest.TestCase):
    def setUp(self):
        self.tv = n.LGTV.__new__(n.LGTV)
        self.tv.lock = n.threading.Lock()
        self.tv.ip, self.tv.last_seen = "", 0              # no IP: only the launch check runs
        self.tv._was_playing, self.tv.launch_error, self.tv.last_launch = False, "", ""
        self.launched = []
        self.tv._auto_launch = lambda stamp: self.launched.append(stamp)
        self.patches = [mock.patch.object(n, "TV_AUTO_LAUNCH", True), mock.patch.object(n, "TV_AUTO_LAUNCH_GAP", 120)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def start_after(self, seconds):
        now = 100000
        self.tv.last_play = now - seconds
        self.tv._tick(now, True, 0)
        for _ in range(50):                                 # the launch runs in its own thread
            if self.launched:
                break
            time.sleep(0.01)

    def test_launches_when_music_starts_after_a_real_gap(self):
        self.start_after(600)
        self.assertEqual(len(self.launched), 1)
        self.assertIn("trying", self.tv.last_launch)

    def test_quick_pause_and_resume_is_left_alone(self):
        self.start_after(10)
        self.assertEqual(self.launched, [])
        self.assertIn("skipped", self.tv.last_launch)

    def test_only_fires_once_while_music_keeps_playing(self):
        self.start_after(600)
        self.tv._tick(100005, True, 0)
        self.assertEqual(len(self.launched), 1)

    def test_switched_off_never_launches(self):
        with mock.patch.object(n, "TV_AUTO_LAUNCH", False):
            self.start_after(600)
        self.assertEqual(self.launched, [])


class BandLogoFiles(unittest.TestCase):
    PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR"

    def png(self, width=400, height=155, interlaced=0):
        head = self.PNG + width.to_bytes(4, "big") + height.to_bytes(4, "big") + bytes([8, 6, 0, 0, interlaced])
        return head + b"\x00" * 400 + b"\x00\x00\x00\x00IEND\xaeB`\x82"

    def test_a_normal_png_is_accepted(self):
        self.assertTrue(n.BandLogos._looks_valid(self.png()))
        self.assertEqual(n.BandLogos._sniff_type(self.png()), "image/png")

    def test_cut_off_and_tiny_pngs_are_refused(self):
        self.assertFalse(n.BandLogos._looks_valid(self.png()[:-20]))
        self.assertFalse(n.BandLogos._looks_valid(self.png(width=40, height=20)))
        self.assertTrue(n.BandLogos._looks_valid(self.png(interlaced=1)))

    def test_svg_from_wikimedia_is_accepted(self):
        svg = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg">' + b"<path/>" * 60 + b"</svg>"
        self.assertTrue(n.BandLogos._looks_valid(svg))
        self.assertEqual(n.BandLogos._sniff_type(svg), "image/svg+xml")

    def test_colour_profile_chunks_are_removed(self):
        def chunk(kind, data):
            return len(data).to_bytes(4, "big") + kind + data + b"\x00\x00\x00\x00"
        sig = b"\x89PNG\r\n\x1a\n"
        data = sig + chunk(b"IHDR", b"\x00" * 13) + chunk(b"iCCP", b"profile") + chunk(b"IDAT", b"pixels") \
            + chunk(b"IEND", b"")
        out = n.BandLogos._strip_png_color_chunks(data)
        self.assertNotIn(b"iCCP", out)
        self.assertIn(b"IDAT", out)
        self.assertTrue(out.endswith(chunk(b"IEND", b"")))


class BandLogoLookup(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        with mock.patch.object(n, "HERE", self.dir):
            self.logos = n.BandLogos("KEY")
        self.logos.cache["the doors"] = {"url": "https://example.org/doors.svg", "mbid": "",
                                         "bytes": b"", "type": "image/svg+xml"}
        self.patches = [mock.patch.object(n, "LOGOS_ENABLED", True), mock.patch.object(n, "LOGO_SKIP", set()),
                        mock.patch.object(n, "LOGO_MODE", "beside"), mock.patch.object(n, "LOGO_KEEP_NAME", set())]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_known_logo_gets_an_address_that_changes_with_the_image(self):
        first = self.logos.lookup("The Doors")["url"]
        self.assertTrue(first.startswith("/api/logo?a=the%20doors&v="))
        self.logos.cache["the doors"]["url"] = "https://example.org/other.png"
        self.assertNotEqual(self.logos.lookup("The Doors")["url"], first)

    def test_switched_off_shows_nothing(self):
        with mock.patch.object(n, "LOGOS_ENABLED", False):
            self.assertIsNone(self.logos.lookup("The Doors"))

    def test_skipped_artist_shows_nothing(self):
        with mock.patch.object(n, "LOGO_SKIP", {"the doors"}):
            self.assertIsNone(self.logos.lookup("The Doors"))

    def test_logo_replaces_the_name_only_when_asked(self):
        self.assertFalse(self.logos.lookup("The Doors")["replace"])           # default: beside the name
        with mock.patch.object(n, "LOGO_MODE", "instead"):
            self.assertTrue(self.logos.lookup("The Doors")["replace"])
            with mock.patch.object(n, "LOGO_KEEP_NAME", {"the doors"}):
                self.assertFalse(self.logos.lookup("The Doors")["replace"])   # symbol logos keep the name

    def test_several_artists_are_looked_up_by_the_first(self):
        found = {"Jason Isbell and the 400 Unit": ("ID-BAND", True)}
        self.logos._find_mbid = lambda name: found.get(name, ("ID-WRONG", False))
        with mock.patch.object(n.time, "sleep", lambda s: None):
            self.assertEqual(self.logos._resolve_artist("Jason Isbell and the 400 Unit, Jason Isbell"),
                             ("ID-BAND", "Jason Isbell and the 400 Unit"))

    def test_a_real_name_with_a_comma_is_kept_whole(self):
        self.logos._find_mbid = lambda name: ("ID-CSNY", True)
        self.assertEqual(self.logos._resolve_artist("Crosby, Stills, Nash & Young"),
                         ("ID-CSNY", "Crosby, Stills, Nash & Young"))

    def test_hd_and_standard_logos_are_ranked_together_by_likes(self):
        reply = json.dumps({"musiclogo": [{"url": "sd", "likes": "2"}],
                            "hdmusiclogo": [{"url": "hd-best", "likes": "9"}, {"url": "hd-low", "likes": "1"}]})

        class Reply(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        with mock.patch.object(n.urllib.request, "urlopen", lambda req, timeout=8: Reply(reply.encode())):
            self.assertEqual(self.logos._find_logo_urls("MBID"), ["hd-best", "sd", "hd-low"])

    def test_no_key_means_no_lookups(self):
        with mock.patch.object(n, "HERE", self.dir):
            self.assertIsNone(n.BandLogos("").lookup("The Doors"))

    def test_debug_page_never_shows_the_key(self):
        self.assertNotIn("KEY", json.dumps(self.logos.debug()))


KOITO_TIMES = {
    "track_id=3": ["2026-12-06T11:46:06Z", "2025-01-02T10:00:00Z"] + ["2020-05-05T09:00:00Z"] * 11,
    "track_id=630": ["2026-12-07T23:14:36Z", "2026-12-01T20:00:00Z"],
}


def fake_koito(request, timeout=0):
    """Pretends to be Koito's read-only API."""
    url = urllib.parse.urlparse(request.full_url)
    q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
    item = lambda t, tid=3, title="In The Lowlands", name="Crowded House": {   # noqa: E731
        "time": t, "track": {"id": tid, "title": title, "artists": [{"id": 3, "name": name}]}}
    if url.path.endswith("/search"):
        text = q["q"].lower()
        if text == "in the lowlands":
            return FakeResponse(json.dumps({"artists": [], "albums": [], "tracks": [
                {"id": 3, "title": "In The Lowlands", "artists": [{"id": 3, "name": "Crowded House"}]},
                {"id": 630, "title": "In The Lowlands", "artists": [{"id": 3, "name": "Crowded House"}]},
                {"id": 99, "title": "In The Lowlands", "artists": [{"id": 7, "name": "Someone Else"}]},
            ]}).encode())
        if text == "crowded house":
            return FakeResponse(json.dumps({"artists": [{"id": 3, "name": "Crowded House"}],
                                            "albums": [], "tracks": None}).encode())
        if text == "intriguer":
            return FakeResponse(json.dumps({"artists": [], "tracks": None, "albums": [
                {"id": 369, "title": "Intriguer", "artists": [{"id": 3, "name": "Crowded House"}]},
                {"id": 5, "title": "Intriguer", "artists": [{"id": 8, "name": "Other Band"}]}]}).encode())
        return FakeResponse(json.dumps({"artists": [], "albums": [], "tracks": None}).encode())
    assert url.path.endswith("/listens"), url.path
    if "from" in q:
        day = time.strftime("%Y-%m-%d", time.localtime(int(q["from"])))
        if day.startswith("2019-"):
            items = [item("2019-12-31T17:37:07Z", 782, "The Mercury", "Turnpike Troubadours"),
                     item("2019-12-31T17:34:03Z", 782, "The Mercury", "Turnpike Troubadours"),
                     item("2019-12-31T17:30:00Z", 5, "Other", "Band")]
            return FakeResponse(json.dumps({"items": items, "total_record_count": 14}).encode())
        return FakeResponse(json.dumps({"items": [], "total_record_count": 0}).encode())
    if "track_id" in q:
        key = "track_id=%s" % q["track_id"]
        times = KOITO_TIMES.get(key, [])
        total = {"3": 13, "630": 2}.get(q["track_id"], 0)
        page, limit = int(q.get("page", 1)), int(q["limit"])
        if page == total and limit == 1 and total:
            return FakeResponse(json.dumps({"items": [item("2005-03-03T08:00:00Z")], "total_record_count": total}).encode())
        return FakeResponse(json.dumps({"items": [item(t) for t in times[:limit]],
                                        "total_record_count": total}).encode())
    if "artist_id" in q:
        return FakeResponse(json.dumps({"items": [], "total_record_count": 1765}).encode())
    if "album_id" in q:
        return FakeResponse(json.dumps({"items": [], "total_record_count": 173 if q["album_id"] == "369" else 9}).encode())
    return FakeResponse(json.dumps({"items": [item("2026-12-07T23:14:36Z")], "total_record_count": 78106}).encode())


class KoitoSource(unittest.TestCase):
    def setUp(self):
        self.patch = mock.patch.object(n.urllib.request, "urlopen", fake_koito)
        self.patch.start()
        self.k = n.Koito("")
        self.k.url = "https://music.example.com"
        self.k.user = self.k.url

    def tearDown(self):
        self.patch.stop()

    def test_counts_add_up_across_duplicate_tracks(self):
        d = self.k._fetch("Crowded House", "Intriguer", "In The Lowlands")
        self.assertEqual(d["track"], 15)            # 13 + 2, not the other artist's track
        self.assertEqual(d["artist"], 1765)
        self.assertEqual(d["album"], 173)           # only the album by this artist

    def test_first_and_last_played(self):
        d = self.k._fetch("Crowded House", "", "In The Lowlands")
        self.assertEqual(n.time.strftime("%Y-%m-%d", n.time.gmtime(d["first"])), "2005-03-03")
        # newest listen overall is 2026-12-07, which is more than 20 minutes ago
        self.assertEqual(n.time.strftime("%Y-%m-%d", n.time.gmtime(d["last"])), "2026-12-07")

    def test_current_play_is_skipped_for_last_played(self):
        now = n.time.time()
        recent = n.time.strftime("%Y-%m-%dT%H:%M:%SZ", n.time.gmtime(now - 60))
        with mock.patch.dict(KOITO_TIMES, {"track_id=630": [recent, "2026-12-01T20:00:00Z"]}):
            d = self.k._fetch("Crowded House", "", "In The Lowlands")
        self.assertEqual(n.time.strftime("%Y-%m-%d", n.time.gmtime(d["last"])), "2026-12-06")

    def test_unknown_track_has_no_plays(self):
        d = self.k._fetch("Nobody", "", "Nothing Here")
        self.assertEqual((d["track"], d["artist"], d["album"]), (0, 0, 0))
        self.assertIsNone(d["first"])

    def test_album_plays_for_idle_screen(self):
        self.assertEqual(self.k.album_plays("Crowded House", "Intriguer"), 173)

    def test_recent_listens_shape(self):
        recent = self.k.recent()
        self.assertEqual(recent[0]["title"], "In The Lowlands")
        self.assertEqual(recent[0]["artist"], "Crowded House")
        self.assertEqual(recent[0]["uts"], 1796685276)

    def test_lookup_text(self):
        self.k.cache[("Crowded House", "Intriguer", "In The Lowlands")] = {
            "t": n.time.time(), "data": self.k._fetch("Crowded House", "Intriguer", "In The Lowlands")}
        out = self.k.lookup("Crowded House", "Intriguer", "In The Lowlands")
        self.assertIn("15 plays of this track", out["text"])
        self.assertIn("173 plays of the album", out["text"])
        self.assertIn("1,765 plays of Crowded House", out["text"])
        self.assertTrue(out["history"].startswith("First scrobbled March 2005"))

    def test_not_ready_without_an_address(self):
        self.assertFalse(n.Koito("").ready)
        self.assertIsNone(n.Koito("").lookup("A", "B", "C"))

    def test_day_tracks(self):
        rows = self.k.day_tracks(time.mktime((2019, 12, 31, 0, 0, 0, 0, 0, -1)), time.mktime((2019, 12, 31, 23, 59, 59, 0, 0, -1)))
        self.assertEqual(rows[0], ("Turnpike Troubadours", "", "The Mercury"))
        self.assertEqual(len(rows), 3)

    def test_on_this_day_uses_koito(self):
        saved = dict(n.ON_THIS_DAY)
        try:
            with mock.patch.object(n, "KOITO", self.k):
                n.ON_THIS_DAY.update({"date": "", "entry": None, "fetching": False})
                n._fetch_on_this_day()
            entry = n.ON_THIS_DAY["entry"]
            self.assertIsNotNone(entry)
            self.assertEqual(entry["year"], 2019)
            self.assertIn(entry["title"], ("The Mercury", "Other"))
        finally:
            n.ON_THIS_DAY.update(saved)

    def test_scrobble_confirmation_names_koito(self):
        with mock.patch.object(n, "DATA_SOURCE", "koito"):
            self.assertEqual(n.ScrobbleWatch.scrobbled_by("tidalconnect"), "Koito")
            self.assertEqual(n.ScrobbleWatch.scrobbled_by("mpd"), "Koito")

    def test_own_scrobbler_is_off_with_koito(self):
        self.assertEqual(n.DATA_SOURCE, "koito")
        self.assertFalse(n.Scrobbler().enabled)

    def test_save_settings_stores_koito_address(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            with open(path, "w") as f:
                json.dump({}, f)
            with mock.patch.object(n, "CONFIG_FILE", path), mock.patch.object(n, "restart_soon"):
                n.save_settings({"data_source": ["koito"], "koito_url": ["music.example.com/"]})
                with open(path) as f:
                    saved = json.load(f)
                self.assertEqual(saved["data_source"], "koito")
                self.assertEqual(saved["koito_url"], "https://music.example.com")
                n.save_settings({"data_source": ["nonsense"], "koito_url": [""]})
                with open(path) as f:
                    self.assertEqual(json.load(f)["data_source"], "koito")


LRC_SAMPLE = "[ar:Someone]\n[00:12.50] First line\n[00:20.00]Second line\n[01:05.5][02:00.25]Chorus\n[00:30.00]\n"


class FakeHttpError(urllib.error.HTTPError):
    def __init__(self, code):
        super().__init__("http://x", code, "err", {}, None)


class LyricsLookup(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.pause = mock.patch.object(n.Lyrics, "PAUSE", 0)
        self.pause.start()
        self.lyr = n.Lyrics()

    def tearDown(self):
        self.pause.stop()

    def fake(self, routes):
        def opener(request, timeout=0):
            url = request.full_url
            self.calls.append(url)
            for needle, result in routes:
                if needle in url:
                    if isinstance(result, Exception):
                        raise result
                    return FakeResponse(json.dumps(result).encode())
            raise FakeHttpError(404)
        return mock.patch.object(n.urllib.request, "urlopen", opener)

    def wait(self, *args):
        for _ in range(100):
            out = self.lyr.lookup(*args)
            if out["status"] != "loading":
                return out
            time.sleep(0.02)
        self.fail("still loading")

    def test_parse_lrc(self):
        lines = n.parse_lrc(LRC_SAMPLE)
        self.assertEqual(lines[0], [12.5, "First line"])
        self.assertEqual([l[0] for l in lines], sorted(l[0] for l in lines))
        self.assertEqual([l for l in lines if l[1] == "Chorus"], [[65.5, "Chorus"], [120.25, "Chorus"]])
        self.assertIn([30.0, ""], lines)            # an empty line is kept as a gap
        self.assertEqual(n.parse_lrc(""), [])

    def test_synced_lyrics_found(self):
        with self.fake([("/get?", {"syncedLyrics": LRC_SAMPLE, "plainLyrics": "plain words"})]):
            out = self.wait("A", "T", "Al", 200)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["synced"][0], [12.5, "First line"])
        self.assertIn("duration=200", self.calls[0])
        self.assertIn("lrclib.net", self.calls[0])

    def test_plain_only(self):
        with self.fake([("/get?", {"syncedLyrics": None, "plainLyrics": "just words"})]):
            out = self.wait("A", "T", "", 0)
        self.assertEqual((out["status"], out["synced"], out["plain"]), ("ok", None, "just words"))
        self.assertNotIn("duration=", self.calls[0])
        self.assertNotIn("album_name", self.calls[0])

    def test_falls_back_to_search_and_picks_closest_length(self):
        results = [{"duration": 300, "syncedLyrics": LRC_SAMPLE},
                   {"duration": 201, "syncedLyrics": None, "plainLyrics": "plain"},
                   {"duration": 199, "syncedLyrics": LRC_SAMPLE}]
        with self.fake([("/search", results)]):
            out = self.wait("A", "T (Remastered 2009)", "", 200)
        self.assertEqual(out["status"], "ok")
        self.assertTrue(out["synced"])
        self.assertTrue(any("/search" in c for c in self.calls))

    def test_nothing_found(self):
        with self.fake([("/search", [])]):
            out = self.wait("A", "T", "", 100)
        self.assertEqual(out["status"], "none")

    def test_instrumental(self):
        with self.fake([("/get?", {"instrumental": True})]):
            out = self.wait("A", "T", "", 100)
        self.assertEqual((out["status"], out.get("instrumental")), ("none", True))

    def test_result_is_cached(self):
        with self.fake([("/get?", {"plainLyrics": "words"})]):
            self.wait("A", "T", "", 100)
            before = len(self.calls)
            self.lyr.lookup("a", "t", "", 100)          # same track, different case
        self.assertEqual(len(self.calls), before)

    def test_network_failure_is_reported_and_retried_later(self):
        with self.fake([("/get?", OSError("down"))]):
            out = self.wait("A", "T", "", 100)
        self.assertEqual(out["status"], "error")
        entry = next(iter(self.lyr.cache.values()))
        self.assertEqual(entry["ttl"], n.Lyrics.TTL_ERROR)

    def test_no_artist_or_title(self):
        self.assertEqual(self.lyr.lookup("", "T")["status"], "none")

    def test_cache_is_bounded(self):
        with mock.patch.object(n.Lyrics, "MAX", 3), self.fake([("/get?", {"plainLyrics": "w"})]):
            for i in range(6):
                self.wait("A", "T%d" % i, "", 100)
        self.assertLessEqual(len(self.lyr.cache), 3)

    def test_settings_save_and_clamp(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            with open(path, "w") as f:
                json.dump({}, f)
            with mock.patch.object(n, "CONFIG_FILE", path), mock.patch.object(n, "restart_soon"):
                n.save_settings({"lyrics_enabled": ["on"], "lyrics_offset": ["0.5"]})
                with open(path) as f:
                    saved = json.load(f)
                self.assertEqual((saved["lyrics_enabled"], saved["lyrics_offset"]), (True, 0.5))
                n.save_settings({"lyrics_offset": ["99"]})
                with open(path) as f:
                    saved = json.load(f)
                self.assertEqual((saved["lyrics_enabled"], saved["lyrics_offset"]), (False, 10.0))
                n.save_settings({"lyrics_offset": ["abc"]})
                with open(path) as f:
                    self.assertEqual(json.load(f)["lyrics_offset"], 0.0)

    def test_settings_page_has_lyrics_section(self):
        html = n.settings_page()
        self.assertIn('name="lyrics_enabled"', html)
        self.assertIn('name="lyrics_offset"', html)


class LookupQueues(unittest.TestCase):
    def test_lyrics_in_flight_is_not_queued_again_and_newest_goes_first(self):
        order, gate = [], threading.Event()

        def find(obj, artist, title, album, duration):
            order.append(title)
            gate.wait(2)
            return {"status": "none"}
        with mock.patch.object(n.Lyrics, "_find", find), mock.patch.object(n.Lyrics, "PAUSE", 0):
            lyr = n.Lyrics()
            lyr.lookup("A", "1")
            time.sleep(0.1)
            for t in ("1", "2", "3", "4", "5", "6", "7", "8"):
                lyr.lookup("A", t)
            self.assertLessEqual(len(lyr.queue), n.Lyrics.QUEUE_MAX)
            gate.set()
            for _ in range(100):
                if not lyr.busy:
                    break
                time.sleep(0.02)
        self.assertEqual(order.count("1"), 1)
        self.assertEqual(order[1], "8")

    def test_play_counts_in_flight_are_not_queued_again(self):
        fetched, gate = [], threading.Event()

        def fetch(obj, artist, album, title):
            fetched.append(title)
            gate.wait(3)
            return {"track": 1, "loved": False, "artist": 1, "album": 1, "first": None, "last": None}
        with mock.patch.object(n.Koito, "_fetch", fetch):
            k = n.Koito("http://x")
            k.lookup("A", "", "T")
            time.sleep(0.8)
            k.lookup("A", "", "T")
            self.assertEqual(k.queue, [])
            gate.set()
            time.sleep(1)
        self.assertEqual(fetched, ["T"])


class LastfmCallback(unittest.TestCase):
    def test_callback_page_is_served(self):
        server = n.ThreadingHTTPServer(("127.0.0.1", 0), n.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = "http://127.0.0.1:%d/lastfm/callback?token=x" % server.server_port
        try:
            with mock.patch.object(n, "lastfm_finish_auth", lambda t: "mark"), \
                    mock.patch.object(n, "restart_soon"):
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(url, timeout=5) as r:
                    self.assertIn(b"Connected to Last.fm as mark", r.read())
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
