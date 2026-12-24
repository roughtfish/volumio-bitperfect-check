#!/usr/bin/env python3
"""
Volumio now-playing page with bit-perfect check.

Runs on the Volumio device and serves a full-screen page for a TV browser:
  http://<volumio-host>:8080

Uses only the Python standard library.
"""

import base64
import calendar
import glob
import hashlib
import html
import json
import os
import random
import re
import socket
import ssl
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.16.4"

# A short fingerprint of this file's own bytes, computed once at startup. Unlike
# VERSION (which only changes when someone remembers to bump it), this changes on
# every single deploy automatically, so it's what the page uses to detect "the
# server has been redeployed since I loaded" and reload itself.
try:
    with open(os.path.abspath(__file__), "rb") as _f:
        BUILD_ID = hashlib.sha256(_f.read()).hexdigest()[:8]
except Exception:
    BUILD_ID = "unknown"

CHANGELOG_URL = "https://github.com/roughtfish/volumio-bitperfect-check/blob/main/CHANGELOG.md"
# The changelog is small, and its first heading is always the newest version
UPDATE_URL = "https://raw.githubusercontent.com/roughtfish/volumio-bitperfect-check/main/CHANGELOG.md"
INSTALL_COMMAND = ("curl -fsSL https://raw.githubusercontent.com/roughtfish/volumio-bitperfect-check/"
                   "main/nowplaying/install.sh | bash")

PORT = 8080
VOLUMIO_API = "http://localhost:3000/api/v1/getState"
VOLUMIO_QUEUE = "http://localhost:3000/api/v1/getQueue"
REFRESH_SECONDS = 5  # how often the page polls for updates

# Discogs settings live in config.json next to this script, so they stay
# out of the code (and out of GitHub). Example config.json:
#   {"discogs_user": "your-username", "discogs_token": "your-token"}
HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = {}
try:
    with open(os.path.join(HERE, "config.json")) as f:
        CONFIG = json.load(f)
except (OSError, ValueError):
    pass
LYRICS_ON = bool(CONFIG.get("lyrics_enabled", False))      # lyrics view (off until switched on in settings)
try:
    LYRICS_OFFSET = max(-10.0, min(10.0, float(CONFIG.get("lyrics_offset", 0))))
except (TypeError, ValueError):
    LYRICS_OFFSET = 0.0
TOAST_SECONDS = 8            # how long the scrobble message shows (0 = off)
try:
    TOAST_SECONDS = max(0, min(60, int(CONFIG.get("toast_seconds", TOAST_SECONDS))))
except (TypeError, ValueError):
    pass
TOAST_UNTIL_NEXT = bool(CONFIG.get("toast_until_next", False))
LED_SCHEMES = ["older", "newer"]
LED_SCHEME = CONFIG.get("zen_led_scheme", "older")      # which of iFi's two manuals your DAC follows
if LED_SCHEME not in LED_SCHEMES:
    LED_SCHEME = "older"
COVER_STYLES = ["normal", "pixel", "duotone", "bw", "halftone", "vinyl", "cd", "cassette"]
COVER_STYLE = CONFIG.get("cover_style", "normal")
if COVER_STYLE not in COVER_STYLES:
    COVER_STYLE = "normal"
PIXEL_BLOCKS = 32            # blocks across for the pixel-art cover
try:
    PIXEL_BLOCKS = max(8, min(96, int(CONFIG.get("pixel_blocks", PIXEL_BLOCKS))))
except (TypeError, ValueError):
    pass
VINYL_WHEN_OWNED = bool(CONFIG.get("vinyl_when_owned", True))
PIXEL_GAP = bool(CONFIG.get("pixel_gap", False))
BUY_QR = bool(CONFIG.get("buy_qr", False))   # QR code to buy records you don't own (off by default)
try:
    REFRESH_SECONDS = max(2, min(60, int(CONFIG.get("refresh_seconds", REFRESH_SECONDS))))
except (TypeError, ValueError):
    pass
DISCOGS_USER = CONFIG.get("discogs_user", "")
DISCOGS_TOKEN = CONFIG.get("discogs_token", "")
CURRENCY = CONFIG.get("currency", "GBP")
LASTFM_USER = CONFIG.get("lastfm_user", "")
LASTFM_KEY = CONFIG.get("lastfm_api_key", "")
LASTFM_SECRET = CONFIG.get("lastfm_secret", "")
LASTFM_SESSION_FILE = os.path.join(HERE, "lastfm_session.json")
FANART_API_KEY = CONFIG.get("fanart_api_key", "")
LOGOS_ENABLED = bool(CONFIG.get("band_logos", True))
LOGO_SKIP = set(a.strip().lower() for a in CONFIG.get("logo_skip_artists", "").split(",") if a.strip())
# "beside": logo next to the artist name. "instead": logo in place of the name,
# except for artists on the keep-name list (for logos that are a symbol, not a name).
LOGO_MODE = CONFIG.get("logo_mode", "beside") if CONFIG.get("logo_mode") in ("beside", "instead") else "beside"
LOGO_KEEP_NAME = set(a.strip().lower() for a in CONFIG.get("logo_keep_name_artists", "").split(",") if a.strip())


def load_lastfm_session():
    """The Last.fm connection lives in its own file, with the key and secret it
    was made with, so replacing config.json can't disconnect scrobbling."""
    try:
        with open(LASTFM_SESSION_FILE) as f:
            data = json.load(f)
        if data.get("session_key") and data.get("api_key") and data.get("secret"):
            return data
    except (OSError, ValueError):
        pass
    # Move an older connection out of config.json
    if CONFIG.get("lastfm_session_key") and CONFIG.get("lastfm_api_key") and CONFIG.get("lastfm_secret"):
        data = {"session_key": CONFIG["lastfm_session_key"],
                "user": CONFIG.get("lastfm_session_user", ""),
                "api_key": CONFIG["lastfm_api_key"], "secret": CONFIG["lastfm_secret"]}
        try:
            save_lastfm_session(data)
        except OSError:
            pass
        return data
    return {}


def save_lastfm_session(data):
    tmp = LASTFM_SESSION_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, LASTFM_SESSION_FILE)


LASTFM_SESSION_DATA = load_lastfm_session()
LASTFM_SESSION = LASTFM_SESSION_DATA.get("session_key", "")
LASTFM_SCROBBLE = CONFIG.get("lastfm_scrobble", True)
# Master switch: off stops every Last.fm feature and request, but keeps the
# username, key, secret and connection saved for when it's switched back on.
LASTFM_ON = bool(CONFIG.get("lastfm_enabled", True))
# Where play counts, history and scrobble checks come from: your own Koito
# server (the default) or Last.fm.
DATA_SOURCE = str(CONFIG.get("data_source", "koito")).strip().lower()
if DATA_SOURCE not in ("koito", "lastfm"):
    DATA_SOURCE = "koito"
KOITO_URL = str(CONFIG.get("koito_url", "") or "").strip().rstrip("/")
if KOITO_URL.startswith("PASTE") or KOITO_URL.startswith("your-"):
    KOITO_URL = ""
if LASTFM_KEY.startswith("PASTE"):
    LASTFM_KEY = ""                  # placeholder not filled in yet
if LASTFM_SECRET.startswith("PASTE"):
    LASTFM_SECRET = ""
if DISCOGS_TOKEN.startswith("PASTE"):
    DISCOGS_TOKEN = ""
if FANART_API_KEY.startswith("PASTE"):
    FANART_API_KEY = ""
if DISCOGS_USER.startswith("your-"):
    DISCOGS_USER = ""
if LASTFM_USER.startswith("your-"):
    LASTFM_USER = ""
LASTFM_REFRESH_MINUTES = 5   # re-check play counts this often for the current track
PRICE_REFRESH_HOURS = 24
PRICE_RETRY = 5 * 60         # seconds before retrying a failed price lookup
COLLECTION_REFRESH_HOURS = 6


def read_dac():
    """Return the format currently being sent to the DAC, or None if idle."""
    for path in sorted(glob.glob("/proc/asound/card*/pcm*p/sub0/hw_params")):
        try:
            with open(path) as f:
                text = f.read()
        except OSError:
            continue
        if text.strip() == "closed":
            continue
        fmt = re.search(r"^format:\s*(\S+)", text, re.M)
        rate = re.search(r"^rate:\s*(\d+)", text, re.M)
        if not rate:
            continue
        fmt = fmt.group(1) if fmt else ""
        rate = int(rate.group(1))

        if fmt.startswith("DSD"):
            bits_per_frame = 32
            if fmt.startswith("DSD_U8"):
                bits_per_frame = 8
            elif fmt.startswith("DSD_U16"):
                bits_per_frame = 16
            multiple = round(rate * bits_per_frame / 44100)
            return {
                "rate_khz": None,
                "depth": 1,
                "label": "DSD%d" % multiple,
                "dsd": multiple,
                "led": led_colour(True, rate, multiple),
            }

        depth = None
        m = re.match(r"S(\d+)", fmt)
        if m:
            depth = int(m.group(1))
        khz = rate / 1000.0
        return {
            "rate_khz": khz,
            "depth": depth,
            "label": "%s kHz / %s-bit" % (fmt_khz(khz), depth if depth else "?"),
            "dsd": None,
            "led": led_colour(False, rate, None),
        }
    return None


def led_colour(is_dsd, rate, multiple, scheme=None):
    """Expected LED colour on an iFi Zen DAC V2.

    iFi's manuals disagree. "older" is the original Zen DAC V2 manual (yellow for
    44.1/48 kHz, white above), which matches a Zen DAC V2 on firmware 7.6b; "newer" is
    the later manual (green up to 96 kHz, yellow above).
    """
    scheme = scheme or LED_SCHEME
    if scheme == "newer":
        if is_dsd:
            if multiple and multiple >= 256:
                return {"name": "Blue", "hex": "#4682ff", "desc": "DSD256"}
            return {"name": "Cyan", "hex": "#00d2e6", "desc": "DSD64/128"}
        if rate <= 96000:
            return {"name": "Green", "hex": "#00d200", "desc": "PCM 44.1-96 kHz"}
        return {"name": "Yellow", "hex": "#ebd700", "desc": "PCM 176.4-384 kHz"}
    if is_dsd:
        if multiple and multiple >= 256:
            return {"name": "Red", "hex": "#ff4d4d", "desc": "DSD256"}
        return {"name": "Cyan", "hex": "#00d2e6", "desc": "DSD64/128"}
    if rate <= 48000:
        return {"name": "Yellow", "hex": "#ebd700", "desc": "PCM 44.1/48 kHz"}
    return {"name": "White", "hex": "#f2f2f2", "desc": "PCM 88.2 kHz and above"}


def fmt_khz(khz):
    if khz is None:
        return "?"
    return ("%.1f" % khz).rstrip("0").rstrip(".")


def parse_number(text):
    m = re.search(r"[\d.]+", text or "")
    return float(m.group(0)) if m else None


# ---------------- QR codes (for the "scan to buy" link) ----------------
# A small QR encoder (byte mode, error correction level M, versions 1-6),
# following the QR Code standard, so the page needs no outside service.

_QR_ECC_PER_BLOCK = [None, 10, 16, 26, 18, 24, 16]     # level M, versions 1-6
_QR_NUM_BLOCKS = [None, 1, 1, 1, 2, 2, 4]


def _gf_mul(x, y):
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree):
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 0x02)
    return result


def _rs_remainder(data, divisor):
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_mul(coef, factor)
    return result


def _qr_raw_modules(ver):
    result = (16 * ver + 128) * ver + 64
    if ver >= 2:
        numalign = ver // 7 + 2
        result -= (25 * numalign - 10) * numalign - 55
    return result


def qr_matrix(text):
    """Return the QR code for text as a list of rows of booleans, or None if too long."""
    data = text.encode("utf-8")
    for ver in range(1, 7):
        capacity = _qr_raw_modules(ver) // 8 - _QR_ECC_PER_BLOCK[ver] * _QR_NUM_BLOCKS[ver]
        if len(data) + 2 <= capacity:            # 4-bit mode + 8-bit length + data
            break
    else:
        return None
    # Data bits: byte mode, length, data, terminator, padding
    bits = [0, 1, 0, 0] + [(len(data) >> i) & 1 for i in range(7, -1, -1)]
    for b in data:
        bits += [(b >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, capacity * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    codewords = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(codewords) < capacity:
        codewords.append(pad)
        pad ^= 0xEC ^ 0x11
    # Error correction, split into blocks and interleaved
    numblocks, ecclen = _QR_NUM_BLOCKS[ver], _QR_ECC_PER_BLOCK[ver]
    rawcodewords = _qr_raw_modules(ver) // 8
    numshort = numblocks - rawcodewords % numblocks
    shortlen = rawcodewords // numblocks
    divisor = _rs_divisor(ecclen)
    blocks, k = [], 0
    for i in range(numblocks):
        dat = codewords[k:k + shortlen - ecclen + (0 if i < numshort else 1)]
        k += len(dat)
        ecc = _rs_remainder(dat, divisor)
        if i < numshort:
            dat = dat + [0]
        blocks.append(dat + ecc)
    final = []
    for i in range(len(blocks[0])):
        for j, blk in enumerate(blocks):
            if i != shortlen - ecclen or j >= numshort:
                final.append(blk[i])

    size = ver * 4 + 17
    mods = [[False] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def setf(x, y, dark):
        mods[y][x] = dark
        func[y][x] = True

    for i in range(size):                       # timing patterns
        setf(6, i, i % 2 == 0)
        setf(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):    # finder patterns + separators
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    dist = max(abs(dx), abs(dy))
                    setf(x, y, dist not in (2, 4))
    if ver >= 2:                                # one alignment pattern for versions 2-6
        a = size - 7
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                setf(a + dx, a + dy, max(abs(dx), abs(dy)) != 1)

    def format_bits(mask):
        d = (0 << 3) | mask                     # level M = 0b00
        rem = d
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        return (d << 10 | rem) ^ 0x5412

    def draw_format(mask):
        b = format_bits(mask)
        bit = lambda i: (b >> i) & 1 == 1
        for i in range(0, 6):
            setf(8, i, bit(i))
        setf(8, 7, bit(6))
        setf(8, 8, bit(7))
        setf(7, 8, bit(8))
        for i in range(9, 15):
            setf(14 - i, 8, bit(i))
        for i in range(0, 8):
            setf(size - 1 - i, 8, bit(i))
        for i in range(8, 15):
            setf(8, size - 15 + i, bit(i))
        setf(8, size - 8, True)                 # always-dark module

    draw_format(0)                              # reserves the format area
    # Place the data, zigzagging up and down in two-module columns
    i = 0
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                upward = ((right + 1) & 2) == 0
                y = size - 1 - vert if upward else vert
                if not func[y][x] and i < len(final) * 8:
                    mods[y][x] = (final[i >> 3] >> (7 - (i & 7))) & 1 == 1
                    i += 1
        right -= 2

    masks = [lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
             lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
             lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
             lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0]

    def masked(m):
        return [[mods[y][x] != (not func[y][x] and masks[m](x, y)) for x in range(size)] for y in range(size)]

    def penalty(g):
        score = 0
        for line in g + [list(c) for c in zip(*g)]:          # runs of five or more
            run = 1
            for a, b in zip(line, line[1:]):
                run = run + 1 if a == b else 1
                if run == 5:
                    score += 3
                elif run > 5:
                    score += 1
        for y in range(size - 1):                            # 2x2 blocks
            for x in range(size - 1):
                if g[y][x] == g[y][x + 1] == g[y + 1][x] == g[y + 1][x + 1]:
                    score += 3
        dark = sum(map(sum, g))
        score += abs(dark * 20 - size * size * 10) // (size * size) * 10
        return score

    best = None
    for m in range(8):
        draw_format(m)
        g = masked(m)
        p = penalty(g)
        if best is None or p < best[0]:
            best = (p, m)
    draw_format(best[1])
    return masked(best[1])


_QR_CACHE = {}


def qr_svg(text):
    """The QR code for text as a small SVG, or "" if it can't be made."""
    if text in _QR_CACHE:
        return _QR_CACHE[text]
    m = qr_matrix(text)
    if not m:
        return ""
    n = len(m)
    path = "".join("M%d %dh1v1h-1z" % (x + 4, y + 4) for y in range(n) for x in range(n) if m[y][x])
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" shape-rendering="crispEdges">'
           '<rect width="100%%" height="100%%" fill="#fff"/><path d="%s" fill="#000"/></svg>' % (n + 8, n + 8, path))
    _QR_CACHE[text] = svg
    return svg


# ---------------- Discogs collection ----------------

REMASTER_WORDS = r"(remaster|version|mix|edit|mono|stereo|deluxe|edition|live|bonus|anniversary|expanded)"


def norm(text):
    """Normalise a title or name for matching."""
    s = (text or "").lower()
    s = re.sub(r"\s*[\(\[][^\)\]]*" + REMASTER_WORDS + r"[^\)\]]*[\)\]]", "", s)
    s = re.sub(r"\s+-\s+[^-]*" + REMASTER_WORDS + r".*$", "", s)
    s = s.replace("&", " and ")
    s = _plain_letters(s)
    s = re.sub(r"^the ", "", s)
    return s


# Letters that don't split into a plain letter plus an accent
LETTER_SWAPS = {"\u00f8": "o", "\u00e6": "ae", "\u0153": "oe", "\u00df": "ss", "\u0142": "l", "\u0111": "d"}


def _plain_letters(s):
    """Drop accents from Latin letters ("Beyonc\u00e9" -> "beyonce") and turn
    punctuation into spaces. Letters and marks in other alphabets are kept."""
    out = []
    latin = False
    for c in unicodedata.normalize("NFKD", s):
        kind = unicodedata.category(c)[0]
        if kind == "M":
            if not latin:
                out.append(c)
            continue
        c = LETTER_SWAPS.get(c, c)
        latin = "a" <= c[0] <= "z"
        out.append(c if kind in "LN" else " ")
    return " ".join(unicodedata.normalize("NFC", "".join(out)).split())


def clean_artist(name):
    """Discogs adds '*' and ' (2)' style suffixes to some artist names."""
    return re.sub(r"\s*\(\d+\)$", "", (name or "").replace("*", "")).strip()


MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def format_added(stamp):
    """Turn Discogs' '2019-05-12T08:41:22-07:00' into '12 May 2019'."""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", stamp or "")
    if not m:
        return ""
    return "%d %s %s" % (int(m.group(3)), MONTHS[int(m.group(2)) - 1], m.group(1))


SYMBOLS = {"GBP": "\u00a3", "USD": "$", "EUR": "\u20ac", "JPY": "\u00a5", "AUD": "A$", "CAD": "C$"}


def money(obj):
    """Format {'value': 12.5, 'currency': 'GBP'} as '\u00a312.50'."""
    if not obj or obj.get("value") is None:
        return ""
    cur = obj.get("currency") or CURRENCY
    return "%s%.2f" % (SYMBOLS.get(cur, cur + " "), float(obj["value"]))


def contains_words(haystack, needle):
    return bool(needle) and (" %s " % needle) in (" %s " % haystack)


def is_vinyl(release):
    """Is any format on this release vinyl? (Older cached entries only know
    the first format, until the next collection refresh.)"""
    return "vinyl" in (release.get("all_formats") or release.get("format") or "").lower()


class Discogs:
    def __init__(self, user, token):
        self.user = user
        self.token = token
        self.lock = threading.Lock()
        self.releases = []                  # collection, basic info
        self.tracklists = {}                # release id -> [normalised titles]
        self.queue = []                     # release ids waiting for a tracklist
        self.prices = {}                    # release id -> marketplace info
        self.price_queue = []               # release ids waiting for prices
        self.price_file = os.path.join(HERE, "discogs_prices.json")
        self.buy = {}                       # "artist|album" -> cost-to-buy info
        self.buy_queue = []
        self.busy = None                    # the price lookup now running
        self.error = ""                     # last error, shown at /api/discogs
        self.coll_failed_at = 0
        self.last_sync = ""
        self.coll_file = os.path.join(HERE, "discogs_collection.json")
        self.tl_file = os.path.join(HERE, "discogs_tracklists_v2.json")
        self._load_cache()
        if user:
            threading.Thread(target=self._collection_loop, daemon=True).start()
            threading.Thread(target=self._tracklist_loop, daemon=True).start()

    # --- HTTP ---
    def _get(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": "VolumioNowPlaying/1.0"})
        if self.token:
            req.add_header("Authorization", "Discogs token=%s" % self.token)
        while True:
            try:
                with urllib.request.urlopen(req, timeout=15) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code == 429:           # rate limited: wait and retry
                    time.sleep(60)
                    continue
                raise

    # --- cache on disk ---
    def _load_cache(self):
        try:
            with open(self.coll_file) as f:
                self.releases = json.load(f)
        except (OSError, ValueError):
            pass
        try:
            with open(self.tl_file) as f:
                self.tracklists = {int(k): v for k, v in json.load(f).items()}
        except (OSError, ValueError):
            pass
        try:
            with open(self.price_file) as f:
                self.prices = {int(k): v for k, v in json.load(f).items()}
        except (OSError, ValueError):
            pass

    def _save(self, path, data):
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, path)

    # --- background workers ---
    def _collection_loop(self):
        backoff = 10          # seconds; grows on repeated failure, resets on success
        while True:
            try:
                releases, page, pages = [], 1, 1
                while page <= pages:
                    data = self._get(
                        "https://api.discogs.com/users/%s/collection/folders/0/releases"
                        "?per_page=100&page=%d" % (self.user, page))
                    pages = data.get("pagination", {}).get("pages", 1)
                    for item in data.get("releases", []):
                        b = item.get("basic_information", {})
                        fmt = ""
                        if b.get("formats"):
                            f0 = b["formats"][0]
                            parts = [f0.get("name", "")] + (f0.get("descriptions") or [])
                            fmt = ", ".join(p for p in parts if p)
                        # Every format on the release, not just the first: a
                        # box set lists "Box Set" first and its Vinyl second.
                        all_fmt = ", ".join(
                            p for f in (b.get("formats") or [])
                            for p in [f.get("name", "")] + (f.get("descriptions") or []) if p)
                        releases.append({
                            "id": b.get("id"),
                            "added": item.get("date_added", ""),
                            "title": b.get("title", ""),
                            "year": b.get("year") or "",
                            "format": fmt,
                            "all_formats": all_fmt,
                            "artists": [clean_artist(a.get("name")) for a in b.get("artists", [])],
                            "cover": b.get("cover_image") or b.get("thumb") or "",
                        })
                    page += 1
                    time.sleep(1.5)
                with self.lock:
                    self.releases = releases
                self._save(self.coll_file, releases)
                self.error = ""
                self.coll_failed_at = 0
                self.last_sync = time.strftime("%Y-%m-%d %H:%M:%S")
                print("Discogs: loaded %d releases" % len(releases), flush=True)
                backoff = 10
                time.sleep(COLLECTION_REFRESH_HOURS * 3600)
            except Exception as e:
                self.error = "Collection: %s" % e
                self.coll_failed_at = time.time()
                print("Discogs error: %s (retrying in %ds)" % (self.error, backoff), flush=True)
                time.sleep(backoff)
                backoff = min(backoff * 2, 300)   # grows towards a 5-minute ceiling

    def _tracklist_loop(self):
        delay = 1.2 if self.token else 2.6   # stay under Discogs' rate limit
        while True:
            rid = None
            price_rid = None
            buy_item = None
            with self.lock:
                if self.queue:
                    rid = self.queue.pop(0)
                elif self.price_queue:
                    price_rid = self.price_queue.pop(0)
                    self.busy = ("price", price_rid)
                elif self.buy_queue:
                    buy_item = self.buy_queue.pop(0)
                    self.busy = ("buy", buy_item[0])
            if price_rid is not None or buy_item is not None:
                try:
                    if price_rid is not None:
                        self._fetch_prices(price_rid, delay)
                    else:
                        self._fetch_buy(buy_item, delay)
                finally:
                    self.busy = None
                continue
            if rid is None or rid in self.tracklists:
                time.sleep(1)
                continue
            try:
                data = self._get("https://api.discogs.com/releases/%d" % rid)
                titles = [norm(t.get("title")) for t in data.get("tracklist", [])
                          if t.get("type_", "track") == "track"]
                with self.lock:
                    self.tracklists[rid] = titles
                    snapshot = dict(self.tracklists)
                self._save(self.tl_file, snapshot)
            except Exception as e:
                self.error = "Tracklist %s: %s" % (rid, e)
                print("Discogs error: %s" % self.error, flush=True)
            time.sleep(delay)

    @staticmethod
    def _retry_later(old):
        """What to keep after a failed price lookup: the last good answer if
        there is one, marked so that it is tried again in a few minutes."""
        info = dict(old) if old else {"failed": True}
        info["t"] = time.time() - PRICE_REFRESH_HOURS * 3600 + PRICE_RETRY
        return info

    def _save_prices(self, rid, info):
        with self.lock:
            self.prices[rid] = info
            snapshot = {k: v for k, v in self.prices.items() if not v.get("failed")}
        self._save(self.price_file, snapshot)

    def _fetch_prices(self, rid, delay):
        info = {"t": time.time(), "lowest": "", "for_sale": None, "vgplus": ""}
        try:
            data = self._get("https://api.discogs.com/marketplace/stats/%d?curr_abbr=%s" % (rid, CURRENCY))
            info["lowest"] = money(data.get("lowest_price"))
            info["for_sale"] = data.get("num_for_sale")
        except Exception as e:
            self.error = "Prices %s: %s" % (rid, e)
            with self.lock:
                self.prices[rid] = self._retry_later(self.prices.get(rid))
            time.sleep(delay)
            return
        time.sleep(delay)
        if self.token:
            try:
                sug = self._get("https://api.discogs.com/marketplace/price_suggestions/%d" % rid)
                info["vgplus"] = money(sug.get("Very Good Plus (VG+)"))
            except Exception:
                pass                        # needs seller settings on Discogs
            time.sleep(delay)
        self._save_prices(rid, info)

    def _fetch_buy(self, item, delay):
        """Find vinyl pressings of an album you don't own and their lowest price."""
        key, artist, album = item
        info = {"t": time.time(), "found": False, "lowest": "", "for_sale": 0}
        try:
            params = urllib.parse.urlencode({
                "type": "release", "format": "Vinyl", "artist": artist,
                "release_title": clean_title(album), "per_page": 5})
            results = self._get("https://api.discogs.com/database/search?" + params).get("results", [])
            time.sleep(delay)
            best = None
            best_id = None
            for r in results[:3]:
                stats = self._get("https://api.discogs.com/marketplace/stats/%d?curr_abbr=%s"
                                  % (r["id"], CURRENCY))
                time.sleep(delay)
                info["found"] = True
                info["for_sale"] += stats.get("num_for_sale") or 0
                lp = stats.get("lowest_price")
                if lp and lp.get("value") is not None and (best is None or lp["value"] < best["value"]):
                    best = lp
                    best_id = r["id"]
            if results:
                info["found"] = True
            info["lowest"] = money(best)
            if best_id:
                # The cheapest pressing's listings on Discogs, cheapest first
                info["buy_url"] = "https://www.discogs.com/sell/release/%d?sort=price%%2Casc" % best_id
        except Exception as e:
            self.error = "Cost to buy: %s" % e
            with self.lock:
                info = self._retry_later(self.buy.get(key))
        with self.lock:
            self.buy[key] = info

    def buy_link(self, artist, album):
        """The link and price for buying a record you don't own, if there are listings."""
        info = self.buy.get(norm(artist) + "|" + norm(clean_title(album))) or {}
        if info.get("buy_url") and info.get("lowest"):
            return {"url": info["buy_url"], "price": info["lowest"]}
        return None

    def _buy_text(self, artist, album):
        key = norm(artist) + "|" + norm(clean_title(album))
        info = self.buy.get(key)
        stale = not info or time.time() - info.get("t", 0) > PRICE_REFRESH_HOURS * 3600
        if stale and self.busy != ("buy", key) and not any(q[0] == key for q in self.buy_queue):
            self.buy_queue.append((key, artist, album))
        if not info:
            return "Checking prices..."
        if info.get("failed"):
            return "Couldn't check prices just now"
        if not info["found"]:
            return "No vinyl pressing found on Discogs"
        if info["lowest"]:
            return "Est. cost from %s \u00b7 %d for sale" % (info["lowest"], info["for_sale"])
        return "None for sale right now"

    def _price_text(self, rid):
        """Return a price line for a release, queueing a refresh if needed."""
        info = self.prices.get(rid)
        stale = not info or time.time() - info.get("t", 0) > PRICE_REFRESH_HOURS * 3600
        if stale and self.busy != ("price", rid) and rid not in self.price_queue:
            self.price_queue.append(rid)
        if not info:
            return "Checking prices..."
        if info.get("failed"):
            return "Couldn't check prices just now"
        parts = []
        if info.get("vgplus"):
            parts.append("VG+ value %s" % info["vgplus"])
        if info.get("lowest"):
            parts.append("lowest listed %s" % info["lowest"])
        if info.get("for_sale") is not None:
            parts.append("%d for sale" % info["for_sale"])
        text = " \u00b7 ".join(parts)
        return text[:1].upper() + text[1:] if text else "No copies for sale"

    def debug(self):
        with self.lock:
            return {
                "user": self.user,
                "token_set": bool(self.token),
                "releases_loaded": len(self.releases),
                "tracklists_cached": len(self.tracklists),
                "tracklists_queued": len(self.queue),
                "last_sync": self.last_sync,
                "error": self.error,
                "config_file": os.path.join(HERE, "config.json"),
                "sample": [r["title"] + " - " + ", ".join(r["artists"]) for r in self.releases[:5]],
                # What the idle screen leaves out of its "picked from N records"
                "not_counted_as_vinyl": [
                    "%s - %s [%s]" % (", ".join(r["artists"]), r["title"], r.get("format") or "no format")
                    for r in self.releases if not is_vinyl(r)],
            }

    # --- matching ---
    def lookup(self, artist, album, title):
        if not self.user:
            return None
        a, al, t = norm(artist), norm(album), norm(title)
        with self.lock:
            by_artist = [r for r in self.releases
                         if any(contains_words(a, norm(n)) or contains_words(norm(n), a)
                                for n in r["artists"])]
            if not by_artist:
                if not album:
                    return {"level": "none", "text": ""}
                return {"level": "notowned", "label": "Not owned on vinyl",
                        "text": self._buy_text(artist, album), "price": ""}

            # Ask the worker to fetch tracklists we don't have yet
            for r in by_artist:
                if r["id"] not in self.tracklists and r["id"] not in self.queue:
                    self.queue.append(r["id"])

            track_hits = [r for r in by_artist if t and t in self.tracklists.get(r["id"], [])]
            album_hits = [r for r in by_artist if al and norm(r["title"]) == al]
            pending = any(r["id"] not in self.tracklists for r in by_artist)
            first = (track_hits or album_hits or [None])[0]
            price = self._price_text(first["id"]) if first else ""

        def describe(r):
            bits = [str(b) for b in (r["year"], r["format"]) if b]
            text = "%s (%s)" % (r["title"], ", ".join(bits)) if bits else r["title"]
            added = format_added(r.get("added"))
            if added:
                text += " \u00b7 added %s" % added
            return text

        hits = track_hits or album_hits
        if hits:
            # Owning the exact album always also satisfies a track match (the track
            # is on that release's own tracklist), so an album match must win even
            # when track_hits is non-empty too — otherwise "album" never fires.
            level = "album" if album_hits else "track"
            label = "Owned on vinyl"
            text = "; ".join(describe(r) for r in hits[:2])
            if len(hits) > 2:
                text += " + %d more" % (len(hits) - 2)
            return {"level": level, "label": label, "text": text, "price": price}

        n = len(by_artist)
        if pending:
            return {"level": "artist", "label": "Checking your vinyl",
                    "text": "%d record%s by this artist..." % (n, "" if n == 1 else "s")}
        if not album:
            return {"level": "artist", "label": "On your vinyl",
                    "text": "%d record%s by this artist" % (n, "" if n == 1 else "s")}
        with self.lock:
            buy = self._buy_text(artist, album)
        return {"level": "notowned", "label": "Not owned on vinyl", "text": buy,
                "price": "You own %d other record%s by this artist" % (n, "" if n == 1 else "s")}


DISCOGS = Discogs(DISCOGS_USER, DISCOGS_TOKEN)


# ---------------- Last.fm play counts ----------------

def clean_title(text):
    """Strip '(2019 Remaster)', '- Remastered' etc. but keep the original case."""
    s = text or ""
    s = re.sub(r"\s*[\(\[][^\)\]]*" + REMASTER_WORDS + r"[^\)\]]*[\)\]]", "", s, flags=re.I)
    s = re.sub(r"\s+-\s+[^-]*" + REMASTER_WORDS + r".*$", "", s, flags=re.I)
    return s.strip()


MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July",
               "August", "September", "October", "November", "December"]


def month_year(uts):
    t = time.localtime(uts)
    return "%s %d" % (MONTH_NAMES[t.tm_mon - 1], t.tm_year)


def time_ago(uts):
    secs = max(0, time.time() - uts)
    for limit, size, unit in [(3600, 60, "minute"), (86400, 3600, "hour"),
                              (86400 * 14, 86400, "day"), (86400 * 60, 86400 * 7, "week"),
                              (86400 * 730, 86400 * 30.44, "month")]:
        if secs < limit:
            n = max(1, int(secs // size))
            return "%d %s%s ago" % (n, unit, "" if n == 1 else "s")
    n = max(2, int(round(secs / (86400 * 365.25))))
    return "%d years ago" % n


def lastfm_get(url):
    """GET a Last.fm API URL. When Last.fm refuses (403 and so on), its reply
    says why, such as "Pro Required"; that reason replaces the bare "Forbidden"
    in the error, which keeps its HTTP code so callers can still check it."""
    req = urllib.request.Request(url, headers={"User-Agent": "VolumioNowPlaying/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        reason = ""
        try:
            body = json.loads(e.read().decode("utf-8"))
            if body.get("message"):
                reason = "%s (Last.fm error %s)" % (body["message"], body.get("error"))
        except Exception:
            pass
        if reason:
            raise urllib.error.HTTPError(e.url, e.code, reason, e.headers, None) from None
        raise


class LastFM:
    def __init__(self, user, key):
        self.user = user
        self.key = key
        self.lock = threading.Lock()
        self.cache = {}                     # (artist, album, title) -> {"t": time, "data": {...}}
        self.queue = []
        self.fetching = None                # the item being looked up right now
        self.error = ""
        self.failed_at = 0
        if user and key:
            threading.Thread(target=self._loop, daemon=True).start()

    source_name = "Last.fm"

    @property
    def ready(self):
        return bool(self.user and self.key)

    def album_plays(self, artist, album):
        al = self._call("album.getInfo", artist=artist, album=album).get("album", {})
        return self._count(al.get("userplaycount"))

    def _call(self, method, **params):
        params.update({"method": method, "api_key": self.key, "username": self.user,
                       "autocorrect": 1, "format": "json"})
        return lastfm_get("https://ws.audioscrobbler.com/2.0/?" + urllib.parse.urlencode(params))

    def _count(self, value):
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    def _fetch(self, artist, album, title):
        data = {"track": 0, "loved": False, "artist": 0, "album": 0, "first": None, "last": None}
        matched = title
        # Track: try the title as-is, then without remaster/edition tags
        for t in [title, clean_title(title)]:
            try:
                tr = self._call("track.getInfo", artist=artist, track=t).get("track", {})
                data["track"] = self._count(tr.get("userplaycount"))
                data["loved"] = str(tr.get("userloved")) == "1"
                if data["track"]:
                    matched = tr.get("name") or t
                    artist_name = (tr.get("artist") or {}).get("name")
                    if artist_name:
                        artist = artist_name
                    break
            except Exception as e:
                self.error = "track.getInfo: %s" % e
            if clean_title(title) == title:
                break
        if data["track"]:
            data["first"], data["last"] = self._history(artist, matched)
        try:
            ar = self._call("artist.getInfo", artist=artist).get("artist", {})
            data["artist"] = self._count(ar.get("stats", {}).get("userplaycount"))
        except Exception as e:
            self.error = "artist.getInfo: %s" % e
        if album:
            for a in [album, clean_title(album)]:
                try:
                    al = self._call("album.getInfo", artist=artist, album=a).get("album", {})
                    data["album"] = self._count(al.get("userplaycount"))
                    if data["album"]:
                        break
                except urllib.error.HTTPError as e:
                    # A 404 here just means this album title didn't match on Last.fm
                    # (we try the raw title and a cleaned version) - not a real error.
                    if e.code != 404:
                        self.error = "album.getInfo: %s" % e
                except Exception as e:
                    self.error = "album.getInfo: %s" % e
                if clean_title(album) == album:
                    break
        return data

    def _scrobble_page(self, artist, track, page):
        """One scrobble of this track: page 1 is the newest."""
        res = self._call("user.getTrackScrobbles", user=self.user, artist=artist,
                         track=track, limit=1, page=page).get("trackscrobbles", {})
        items = res.get("track") or []
        if isinstance(items, dict):
            items = [items]
        total = self._count(res.get("@attr", {}).get("totalPages"))
        uts = None
        for it in items:
            d = it.get("date") or {}
            if d.get("uts"):
                uts = int(d["uts"])
        return uts, total

    def _history(self, artist, track):
        """Return (first scrobble, last scrobble before this play) as Unix times."""
        try:
            newest, total = self._scrobble_page(artist, track, 1)
            if not newest or not total:
                return None, None
            first = newest if total == 1 else self._scrobble_page(artist, track, total)[0]
            last = newest
            # If the newest scrobble is this play, use the one before it
            if time.time() - newest < 20 * 60:
                last = self._scrobble_page(artist, track, 2)[0] if total > 1 else None
            return first, last
        except Exception as e:
            self.error = "user.getTrackScrobbles: %s" % e
            return None, None

    def _loop(self):
        while True:
            item = None
            with self.lock:
                if self.queue:
                    item = self.fetching = self.queue.pop(0)
            if item is None:
                time.sleep(0.5)
                continue
            self.error = ""
            data = self._fetch(*item)
            if self.error and not any([data["track"], data["artist"], data["album"]]):
                print("Last.fm error: %s" % self.error, flush=True)
                data = None                 # don't show zeros when Last.fm failed
                self.failed_at = time.time()
            else:
                self.failed_at = 0
            with self.lock:
                self.cache[item] = {"t": time.time(), "data": data}
                self.fetching = None

    def lookup(self, artist, album, title):
        if not (self.user and self.key and artist and title):
            return None
        key = (artist, album or "", title)
        with self.lock:
            entry = self.cache.get(key)
            stale = not entry or time.time() - entry["t"] > LASTFM_REFRESH_MINUTES * 60
            if stale and key not in self.queue and key != self.fetching:
                self.queue.append(key)
        if not entry:
            return {"text": "Checking scrobbles..."}
        d = entry["data"]
        if d is None:
            return None

        def plays(n):
            return "%s play%s" % ("{:,}".format(n), "" if n == 1 else "s")

        parts = []
        parts.append(plays(d["track"]) + " of this track" if d["track"] else "First play of this track")
        if d["album"]:
            parts.append(plays(d["album"]) + " of the album")
        if d["artist"]:
            parts.append(plays(d["artist"]) + " of " + artist)
        history = []
        if d.get("first"):
            history.append("First scrobbled " + month_year(d["first"]))
        if d.get("last"):
            history.append("last played " + time_ago(d["last"]))
        hist = " \u00b7 ".join(history)
        return {"text": " \u00b7 ".join(parts), "loved": d["loved"],
                "history": hist[:1].upper() + hist[1:]}



# ---------------- Koito play counts ----------------
# Koito is a self-hosted scrobble server. Its listening history is public, so
# the page only reads it. The same lookup() as Last.fm, so the rest of the page
# doesn't care which one is in use. The same song can exist under more than one
# id in Koito (for example one imported and one scrobbled live), so every
# matching id is counted and the totals are added up.

class Koito(LastFM):
    source_name = "Koito"

    def __init__(self, url):
        self.url = url
        self.user = url
        self.key = "koito"
        self.lock = threading.Lock()
        self.cache = {}
        self.queue = []
        self.fetching = None
        self.error = ""
        self.failed_at = 0
        if url:
            threading.Thread(target=self._loop, daemon=True).start()

    @property
    def ready(self):
        return bool(self.url)

    # --- talking to Koito ---
    def _get(self, path, **params):
        query = urllib.parse.urlencode(params)
        req = urllib.request.Request(self.url + "/apis/web/v1/" + path + ("?" + query if query else ""),
                                     headers={"User-Agent": "VolumioNowPlaying/1.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8"))

    def _listens(self, **params):
        params.setdefault("period", "all_time")
        return self._get("listens", **params)

    def _total(self, **filters):
        return self._count(self._listens(limit=1, **filters).get("total_record_count"))

    @staticmethod
    def _when(text):
        try:
            return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))
        except (TypeError, ValueError):
            return None

    def _times(self, total, **filters):
        """(the two newest listen times, the oldest listen time) for these filters."""
        newest = [self._when(i.get("time")) for i in self._listens(limit=2, **filters).get("items") or []]
        newest = [t for t in newest if t]
        oldest = None
        for page in ([total, total - 1] if total > 1 else [1]):
            items = self._listens(limit=1, page=page, **filters).get("items") or []
            if items:
                oldest = self._when(items[0].get("time"))
                break
        return newest, oldest

    @staticmethod
    def _artist_ok(names, artist):
        a = norm(artist)
        for n in names:
            b = norm(n)
            if b == a or contains_words(a, b) or contains_words(b, a):
                return True
        return False

    @staticmethod
    def _names(item):
        out = []
        for a in item.get("artists") or []:
            out.append(a.get("name", "") if isinstance(a, dict) else str(a))
        return out

    def _track_ids(self, artist, title):
        ids, wanted = [], norm(clean_title(title))
        for q in dict.fromkeys([title, clean_title(title)]):
            for t in self._get("search", q=q).get("tracks") or []:
                if norm(clean_title(t.get("title", ""))) == wanted and \
                        self._artist_ok(self._names(t), artist) and t["id"] not in ids:
                    ids.append(t["id"])
        return ids

    def _artist_ids(self, artist):
        return [a["id"] for a in self._get("search", q=artist).get("artists") or []
                if norm(a.get("name", "")) == norm(artist)]

    def _album_ids(self, artist, album):
        ids, wanted = [], norm(clean_title(album))
        for q in dict.fromkeys([album, clean_title(album)]):
            for a in self._get("search", q=q).get("albums") or []:
                names = self._names(a)
                if norm(clean_title(a.get("title", ""))) == wanted and \
                        (not names or self._artist_ok(names, artist)) and a["id"] not in ids:
                    ids.append(a["id"])
        return ids

    def _sum(self, key, ids):
        return sum(self._total(**{key: i}) for i in ids)

    def _fetch(self, artist, album, title):
        data = {"track": 0, "loved": False, "artist": 0, "album": 0, "first": None, "last": None}
        try:
            ids = self._track_ids(artist, title)
            times_new, times_old = [], []
            for i in ids:
                n = self._total(track_id=i)
                data["track"] += n
                if n:
                    newest, oldest = self._times(n, track_id=i)
                    times_new += newest
                    if oldest:
                        times_old.append(oldest)
            if times_old:
                data["first"] = min(times_old)
                times_new.sort(reverse=True)
                # If the newest listen is this play, use the one before it
                if times_new and time.time() - times_new[0] < 20 * 60:
                    data["last"] = times_new[1] if len(times_new) > 1 else None
                elif times_new:
                    data["last"] = times_new[0]
        except Exception as e:
            self.error = "tracks: %s" % e
        try:
            data["artist"] = self._sum("artist_id", self._artist_ids(artist))
        except Exception as e:
            self.error = "artist: %s" % e
        if album:
            try:
                data["album"] = self._sum("album_id", self._album_ids(artist, album))
            except Exception as e:
                self.error = "album: %s" % e
        return data

    def album_plays(self, artist, album):
        return self._sum("album_id", self._album_ids(artist, album))

    def recent(self):
        """The newest listens, in the same shape the scrobble watcher expects."""
        out = []
        for it in self._listens(limit=20).get("items") or []:
            uts = self._when(it.get("time"))
            track = it.get("track") or {}
            if uts:
                out.append({"uts": uts, "title": track.get("title") or "",
                            "artist": ", ".join(self._names(track))})
        return out

    def day_tracks(self, start, end):
        """(artist, album, title) for what you played between two Unix times."""
        res = self._listens(**{"from": int(start), "to": int(end), "limit": 50})
        out = []
        for it in res.get("items") or []:
            t = it.get("track") or {}
            names = self._names(t)
            if names and t.get("title"):
                out.append((", ".join(names), "", t["title"]))
        return out




KOITO = Koito(KOITO_URL)
if DATA_SOURCE == "koito":
    LASTFM = KOITO
else:
    LASTFM = LastFM(LASTFM_USER, LASTFM_KEY) if LASTFM_ON else LastFM("", "")


# ---------------- LG TV keep-alive ----------------
# Stops the LG webOS screen-saver by sending the TV a tiny input every minute,
# the same way phone remote apps do. The TV's address is picked up
# automatically from the TV browser that has the page open.

TV_ENABLED = CONFIG.get("tv_keepalive", True)
TV_FIXED_IP = CONFIG.get("tv_ip", "")
TV_INPUT = CONFIG.get("tv_keepalive_input", "move")    # "move" or a button name such as "BLUE"
TV_ONLY_PLAYING = CONFIG.get("tv_keepalive_only_when_playing", True)
TV_INTERVAL = 60                                       # seconds between nudges

# Wake the TV and launch the webOS app when playback starts. tv_mac lets it
# wake a fully-off TV (via Wake-on-LAN); without it, this only helps when the
# TV is already on but showing something else.
TV_AUTO_LAUNCH = bool(CONFIG.get("tv_auto_launch", True))
# Only auto-switch after this many seconds of not playing, so a quick pause/
# resume doesn't yank the TV away from whatever else it's showing. 0 means
# every resume switches.
try:
    TV_AUTO_LAUNCH_GAP = max(0, min(3600, int(CONFIG.get("tv_auto_launch_gap", 120))))
except (TypeError, ValueError):
    TV_AUTO_LAUNCH_GAP = 120
TV_MAC = CONFIG.get("tv_mac", "")
TV_APP_ID = "com.roughtfish.nowplaying"
TV_SCREEN_OFF_MIN = 15       # turn the TV screen off after this many minutes with nothing playing (0 = never)
try:
    TV_SCREEN_OFF_MIN = max(0, min(240, int(CONFIG.get("tv_screen_off_minutes", TV_SCREEN_OFF_MIN))))
except (TypeError, ValueError):
    pass
# Different webOS versions accept the screen commands in different ways, so try each.
# Newer firmware refuses them when asked directly ("404 no such service or method"),
# but still runs them when they're wrapped in a notification that's opened and
# closed straight away (the "luna alert" workaround used by bscpylgtv and ColorControl).
SCREEN_OFF_URIS = ["ssap://com.webos.service.tvpower/power/turnOffScreen",
                   "ssap://com.webos.service.tv.power/turnOffScreen",
                   "luna://com.webos.service.tvpower/power/turnOffScreen"]
SCREEN_ON_URIS = ["ssap://com.webos.service.tvpower/power/turnOnScreen",
                  "ssap://com.webos.service.tv.power/turnOnScreen",
                  "luna://com.webos.service.tvpower/power/turnOnScreen"]
TV_KEY_FILE = os.path.join(HERE, "lgtv_key.json")

TV_MANIFEST = {
    "manifestVersion": 1,
    "appVersion": "1.0",
    "signed": {
        "appId": "com.volumio.nowplaying",
        "vendorId": "com.volumio",
        "localizedAppNames": {"": "Volumio now playing"},
        "localizedVendorNames": {"": "Volumio now playing"},
        "permissions": ["CONTROL_INPUT_JOYSTICK", "CONTROL_MOUSE_AND_KEYBOARD", "CONTROL_POWER",
                        "CONTROL_TV_SCREEN", "WRITE_NOTIFICATION_ALERT", "LAUNCH", "LAUNCH_WEBAPP",
                        "APP_TO_APP", "READ_NETWORK_STATE"],
        "serial": "volumio-nowplaying",
    },
    "permissions": ["CONTROL_INPUT_JOYSTICK", "CONTROL_MOUSE_AND_KEYBOARD", "CONTROL_POWER",
                        "CONTROL_TV_SCREEN", "WRITE_NOTIFICATION_ALERT", "LAUNCH", "LAUNCH_WEBAPP",
                        "APP_TO_APP", "READ_NETWORK_STATE"],
    "signatures": [],
}


class WebSocket:
    """A minimal WebSocket client (text frames only), using the standard library."""

    def __init__(self, url, timeout=10):
        u = urllib.parse.urlparse(url)
        secure = u.scheme == "wss"
        port = u.port or (443 if secure else 80)
        raw = socket.create_connection((u.hostname, port), timeout=timeout)
        if secure:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE     # LG TVs use a self-signed certificate
            raw = ctx.wrap_socket(raw, server_hostname=u.hostname)
        self.sock = raw
        key = base64.b64encode(os.urandom(16)).decode()
        path = (u.path or "/") + (("?" + u.query) if u.query else "")
        req = ("GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path, u.hostname, port, key))
        self.sock.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(1024)
            if not chunk:
                raise IOError("connection closed during handshake")
            head += chunk
        status_line = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status_line:
            raise IOError("handshake failed: %s" % status_line.decode(errors="replace"))
        self.buf = head.split(b"\r\n\r\n", 1)[1]

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise IOError("connection closed")
            self.buf += chunk
        data, self.buf = self.buf[:n], self.buf[n:]
        return data

    def send(self, text, opcode=0x1):
        payload = text.encode("utf-8") if isinstance(text, str) else text
        header = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += n.to_bytes(2, "big")
        else:
            header.append(0x80 | 127)
            header += n.to_bytes(8, "big")
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + mask + masked)

    def recv(self):
        while True:
            b1, b2 = self._read(2)
            opcode = b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = int.from_bytes(self._read(2), "big")
            elif n == 127:
                n = int.from_bytes(self._read(8), "big")
            mask = self._read(4) if b2 & 0x80 else None
            data = self._read(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x9:                       # ping -> pong
                self.send(data, opcode=0xA)
                continue
            if opcode == 0x8:
                raise IOError("connection closed by TV")
            if opcode in (0x1, 0x0):
                return data.decode("utf-8", errors="replace")

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


def send_wol(mac):
    """Broadcast a Wake-on-LAN magic packet to the given MAC address."""
    hexmac = re.sub(r"[^0-9A-Fa-f]", "", mac)
    if len(hexmac) != 12:
        raise ValueError("MAC address should look like AA:BB:CC:DD:EE:FF")
    packet = b"\xff" * 6 + bytes.fromhex(hexmac) * 16
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(packet, ("255.255.255.255", 9))
    finally:
        sock.close()


def read_arp_mac(ip):
    """Look up ip's MAC address in this box's own ARP table (/proc/net/arp).

    Works regardless of whether the TV's own SSAP API exposes its MAC - the
    box only needs to have talked to that IP recently (which it just has,
    if we're calling this right after connecting to it).
    """
    try:
        with open("/proc/net/arp") as f:
            lines = f.readlines()[1:]          # skip the header row
    except OSError:
        return None
    for line in lines:
        cols = line.split()
        if len(cols) >= 4 and cols[0] == ip and cols[3] != "00:00:00:00:00:00":
            return cols[3].upper()
    return None


def discover_tv_ip(timeout=3):
    """Find an LG webOS TV on the local network via SSDP, without already
    knowing its IP - the same mechanism LG's own remote apps use to find a TV."""
    msg = ("M-SEARCH * HTTP/1.1\r\n"
           "HOST: 239.255.255.250:1900\r\n"
           "MAN: \"ssdp:discover\"\r\n"
           "MX: 2\r\n"
           "ST: urn:lge-com:service:webos-second-screen:1\r\n\r\n").encode()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(msg, ("239.255.255.250", 1900))
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                break
            if b"lge-com" in data.lower() or b"webos" in data.lower():
                return addr[0]
    finally:
        sock.close()
    return None


def arp_lookup(ip):
    """The MAC address for an IP, from this machine's own ARP cache. Reliable
    once we've exchanged any traffic with that device on the local network -
    which the SSDP discovery above, or any earlier connection, already did."""
    try:
        with open("/proc/net/arp") as f:
            next(f)      # header line
            for line in f:
                parts = line.split()
                if len(parts) >= 4 and parts[0] == ip and parts[3] != "00:00:00:00:00:00":
                    return parts[3]
    except OSError:
        pass
    return None


class LGTV:
    def __init__(self):
        self.lock = threading.Lock()           # ip and last_seen
        self.conn_lock = threading.Lock()      # the control connection
        self._ws = None
        self._ws_url = None
        self._was_playing = False
        self.launch_error = ""
        self.last_launch = "No playback start seen since this page restarted"
        self.ip = TV_FIXED_IP
        self.last_seen = 0          # when the TV browser last polled the page
        self.status = "Waiting for the TV to open the page"
        self.last_play = time.time()
        self.screen_off = False       # did we turn the screen off?
        self.screen_off_at = 0
        self.screen_status = "On"
        self.screen_error = ""
        self.screen_uri = 0           # which of the command names worked last time
        self.screen_method = ""
        self.last_ok = ""
        self.error = ""
        self.key = ""
        try:
            with open(TV_KEY_FILE) as f:
                self.key = json.load(f).get("client_key", "")
        except (OSError, ValueError):
            pass
        if TV_ENABLED or TV_SCREEN_OFF_MIN:
            threading.Thread(target=self._loop, daemon=True).start()

    def seen(self, ip, user_agent):
        """Called for every page poll; remembers the TV if it's an LG browser."""
        ua = (user_agent or "").lower()
        if "web0s" in ua or "webos" in ua or "smarttv" in ua:
            with self.lock:
                if not TV_FIXED_IP:
                    self.ip = ip
                self.last_seen = time.time()

    def _connect(self):
        """Open the control connection and register (pairing the first time)."""
        errors = []
        for label, url in (("secure, port 3001", "wss://%s:3001/" % self.ip),
                           ("plain, port 3000", "ws://%s:3000/" % self.ip)):
            try:
                ws = WebSocket(url)
            except Exception as e:
                # Keep both: newer TVs always refuse the plain route, so its
                # error alone would hide why the secure one failed.
                errors.append("%s: %s" % (label, e or type(e).__name__))
                continue
            payload = {"forcePairing": False, "pairingType": "PROMPT", "manifest": TV_MANIFEST}
            if self.key:
                payload["client-key"] = self.key
            ws.send(json.dumps({"type": "register", "id": "register_0", "payload": payload}))
            deadline = time.time() + 60
            ws.sock.settimeout(65)
            while time.time() < deadline:
                msg = json.loads(ws.recv())
                if msg.get("type") == "registered":
                    new_key = (msg.get("payload") or {}).get("client-key")
                    if new_key and new_key != self.key:
                        self.key = new_key
                        with open(TV_KEY_FILE, "w") as f:
                            json.dump({"client_key": new_key}, f)
                        print("LG TV: paired", flush=True)
                    ws.sock.settimeout(10)
                    return ws, url
                if msg.get("type") == "response" and (msg.get("payload") or {}).get("pairingType"):
                    self.status = "Accept the connection request on the TV"
                    print("LG TV: waiting for you to accept the prompt on the TV", flush=True)
                if msg.get("type") == "error":
                    ws.close()
                    raise IOError("TV refused: %s" % msg.get("error"))
            ws.close()
            raise IOError("pairing prompt was not accepted in time")
        raise IOError("could not connect to the TV (%s)" % "; ".join(errors))

    def _get_ws(self):
        """Reuse the open control connection if we have one, else open a new one.

        Holds conn_lock for the whole check-and-connect so two threads (the
        keep-alive loop and a settings-page request, say) can't both see "no
        connection" and race to open one at once - the TV only accepts one
        connection attempt at a time and slams the loser shut mid-handshake.
        """
        with self.conn_lock:
            if self._ws is None:
                self._ws, self._ws_url = self._connect()
            return self._ws

    def _drop_ws(self):
        with self.conn_lock:
            ws, self._ws = self._ws, None
        if ws:
            ws.close()

    def _with_ws(self, fn):
        """Run fn(ws) on the persistent connection; reconnect once on failure."""
        try:
            return fn(self._get_ws())
        except Exception:
            self._drop_ws()
            return fn(self._get_ws())

    def nudge(self):
        self._with_ws(self._do_nudge)

    @staticmethod
    def _do_nudge(ws):
        pointer = None
        try:
            ws.send(json.dumps({"type": "request", "id": "pointer_1",
                                "uri": "ssap://com.webos.service.networkinput/getPointerInputSocket"}))
            path = None
            for _ in range(5):
                msg = json.loads(ws.recv())
                if msg.get("id") == "pointer_1":
                    path = (msg.get("payload") or {}).get("socketPath")
                    if not path:
                        raise IOError("TV did not allow remote input: %s" % (msg.get("error") or msg.get("payload")))
                    break
            if not path:
                raise IOError("no reply from the TV")
            pointer = WebSocket(path)
            if TV_INPUT == "move":
                # A one-pixel nudge there and back: resets the idle timer
                pointer.send("type:move\ndx:1\ndy:0\ndown:0\n\n")
                time.sleep(0.2)
                pointer.send("type:move\ndx:-1\ndy:0\ndown:0\n\n")
            else:
                pointer.send("type:button\nname:%s\n\n" % TV_INPUT)
        finally:
            if pointer:
                pointer.close()

    @staticmethod
    def _ask(ws, rid, uri, payload):
        """Send one request and wait for its reply. Returns (ok, reply payload, error)."""
        ws.send(json.dumps({"type": "request", "id": rid, "uri": uri, "payload": payload}))
        reply = None
        for _ in range(5):
            msg = json.loads(ws.recv())
            if msg.get("id") == rid:
                reply = msg
                break
        body = (reply or {}).get("payload") or {}
        ok = bool(reply) and reply.get("type") == "response" and body.get("returnValue", True) is not False
        error = "" if ok else ((reply or {}).get("error") or body.get("errorText") or "no reply")
        return ok, body, error

    def _luna(self, ws, rid, uri, params):
        """Run a luna command via a notification that's opened and closed at once."""
        alert = {"message": " ", "buttons": [{"label": "", "onClick": uri, "params": params}],
                 "onclose": {"uri": uri, "params": params}, "onfail": {"uri": uri, "params": params}}
        ok, body, error = self._ask(ws, rid + "_open", "ssap://system.notifications/createAlert", alert)
        if not ok or not body.get("alertId"):
            return False, error or "no notification ID"
        ok, body, error = self._ask(ws, rid + "_close", "ssap://system.notifications/closeAlert",
                                    {"alertId": body["alertId"]})
        return ok, error

    def screen(self, on):
        """Turn the TV's screen on or off (the TV itself stays on)."""
        uris = SCREEN_ON_URIS if on else SCREEN_OFF_URIS
        order = [self.screen_uri] + [i for i in range(len(uris)) if i != self.screen_uri]

        def run(ws):
            errors = []
            for i in order:
                rid = "screen_%d" % i
                if uris[i].startswith("luna://"):
                    ok, error = self._luna(ws, rid, uris[i], {"standbyMode": "active"})
                else:
                    ok, body, error = self._ask(ws, rid, uris[i], {"standbyMode": "active"})
                if ok:
                    self.screen_uri = i
                    self.screen_method = "notification workaround" if uris[i].startswith("luna://") else "direct"
                    return True
                errors.append(error)
            message = "TV refused the screen command: %s" % "; ".join(dict.fromkeys(errors))
            if any("401" in str(x) for x in errors):
                message += ". Tick \u201cPair the TV again\u201d on the settings page and accept the pop-up on the TV"
            raise IOError(message)

        return self._with_ws(run)

    def get_mac(self):
        """Find the TV's MAC address, for Wake-on-LAN."""
        def run(ws):
            ok, body, error = self._ask(ws, "netinfo_1",
                                         "ssap://com.webos.service.connectionmanager/getStatus", {})
            if not ok:
                raise IOError("TV would not report its network status: %s" % error)
            for key in ("wiredInfo", "wifiInfo"):
                mac = (body.get(key) or {}).get("macAddress")
                if mac:
                    return mac
            raise IOError("the TV's reply didn't include a MAC address")

        try:
            return self._with_ws(run)
        except Exception as ssap_error:
            # This webOS version doesn't support that call - fall back to
            # reading this box's own ARP table for the TV's IP instead.
            with self.lock:
                ip = self.ip
            mac = ip and read_arp_mac(ip)
            if mac:
                return mac
            raise ssap_error

    def _auto_launch(self, stamp):
        self.wake_and_launch()
        if self.launch_error:
            self.last_launch = "%s: failed - %s" % (stamp, self.launch_error)
        else:
            self.last_launch = "%s: launched" % stamp

    def wake_and_launch(self):
        """Wake the TV (if we can) and bring this page's app to the front."""
        def run(ws):
            ok, body, error = self._ask(ws, "launch_1", "ssap://system.launcher/launch",
                                         {"id": TV_APP_ID})
            if not ok:
                raise IOError("launch failed: %s" % error)

        try:
            self._with_ws(run)
            self.launch_error = ""
            return
        except Exception as e:
            self.launch_error = str(e)

        if not TV_MAC:
            return         # can't wake a fully-off TV without its MAC address
        try:
            send_wol(TV_MAC)
        except Exception as e:
            self.launch_error = "Wake-on-LAN: %s" % e
            return
        # Give the TV time to boot and reappear on the network, then retry.
        for _ in range(8):
            time.sleep(3)
            try:
                self._drop_ws()
                self._with_ws(run)
                self.launch_error = ""
                return
            except Exception as e:
                self.launch_error = str(e)

    def _loop(self):
        last_nudge = time.time()
        while True:
            time.sleep(5)
            now = time.time()
            try:
                playing = VOLUMIO.get().get("status") == "play"
            except Exception:
                playing = PLAYER.get("status") == "play"
            last_nudge = self._tick(now, playing, last_nudge)

    def _tick(self, now, playing, last_nudge):
        """One check: screen on/off, then (once a minute) the keep-alive nudge."""
        # Playback just started after a real gap (not just a quick pause/
        # resume): wake the TV and bring this page's app to the front. Runs
        # in its own thread since waking a cold TV can take a while, and
        # checked before the "do we know the TV's IP" bail-out below, since
        # a Wake-on-LAN packet doesn't need that at all.
        if playing and not self._was_playing:
            stamp = time.strftime("%H:%M:%S", time.localtime(now))
            gap = int(now - self.last_play)
            if not TV_AUTO_LAUNCH:
                self.last_launch = "%s: skipped, auto-launch is switched off" % stamp
            elif gap < TV_AUTO_LAUNCH_GAP:
                self.last_launch = ("%s: skipped, music had only been stopped for %ds (needs %ds)"
                                    % (stamp, gap, TV_AUTO_LAUNCH_GAP))
            else:
                self.last_launch = "%s: trying (music had been stopped for %ds)" % (stamp, gap)
                threading.Thread(target=self._auto_launch, args=(stamp,), daemon=True).start()
        self._was_playing = playing

        with self.lock:
            ip, seen = self.ip, self.last_seen
        if not ip:
            return last_nudge
        page_open = now - seen <= 3 * REFRESH_SECONDS + 10
        if playing:
            self.last_play = now

        # Music has started again: turn the screen back on
        if self.screen_off and playing:
            try:
                self.screen(True)
                self.screen_off = False
                self.screen_status = "On"
                self.screen_error = ""
            except Exception as e:
                self.screen_error = str(e)

        # Nothing playing for a while, and the TV is showing the page: screen off.
        # (Repeated now and then in case someone switched it back on with the remote.)
        idle_long = TV_SCREEN_OFF_MIN and not playing and now - self.last_play >= TV_SCREEN_OFF_MIN * 60
        if idle_long and page_open and (not self.screen_off or now - self.screen_off_at >= TV_SCREEN_OFF_MIN * 60):
            try:
                self.screen(False)
                self.screen_off = True
                self.screen_off_at = now
                self.screen_status = "Off since %s (nothing playing)" % time.strftime("%H:%M", time.localtime(now))
                self.screen_error = ""
            except Exception as e:
                self.screen_error = str(e)
                self.screen_off_at = now      # don't retry every 5 seconds

        # The keep-alive nudge, once a minute
        if not TV_ENABLED or now - last_nudge < TV_INTERVAL:
            return last_nudge
        last_nudge = now
        if not page_open:
            self.status = "TV page not open"
        elif self.screen_off:
            self.status = "Screen off, not nudging"   # a button press would wake the screen
        elif TV_ONLY_PLAYING and not playing:
            self.status = "Paused, letting the screen-saver run"
        else:
            try:
                self.nudge()
                self.status = "Keeping the TV awake"
                self.last_ok = time.strftime("%H:%M:%S")
                self.error = ""
            except Exception as e:
                self.error = str(e)
                self.status = "Error"
                print("LG TV error: %s" % e, flush=True)
        return last_nudge

    def debug(self):
        return {
            "enabled": TV_ENABLED,
            "tv_ip": self.ip,
            "paired": bool(self.key),
            "status": self.status,
            "last_nudge": self.last_ok,
            "error": self.error,
            "input": TV_INPUT,
            "only_when_playing": TV_ONLY_PLAYING,
            "screen_off_after_minutes": TV_SCREEN_OFF_MIN,
            "screen": self.screen_status,
            "screen_error": self.screen_error,
            "screen_method": self.screen_method,
            "auto_launch": TV_AUTO_LAUNCH,
            "mac_set": bool(TV_MAC),
            "auto_launch_gap_seconds": TV_AUTO_LAUNCH_GAP,
            "last_launch": self.last_launch,
            "launch_error": self.launch_error,
        }


PLAYER = {"status": ""}
TV = LGTV()


# ---------------- iFi DAC firmware ----------------

FIRMWARE = {"t": 0, "info": None}


def dac_firmware():
    """Detect an iFi DAC and its firmware from USB, e.g. bcdDevice 076c -> 7.6c ('c' = GTO)."""
    if time.time() - FIRMWARE["t"] < 60:
        return FIRMWARE["info"]
    info = None
    for d in glob.glob("/sys/bus/usb/devices/*"):
        try:
            with open(os.path.join(d, "idVendor")) as f:
                vendor = f.read().strip().lower()
            if vendor != "20b1":                    # XMOS, used by iFi's USB interface
                continue
            with open(os.path.join(d, "product")) as f:
                product = f.read().strip()
            if "ifi" not in product.lower():
                continue
            with open(os.path.join(d, "bcdDevice")) as f:
                bcd = f.read().strip().lower()
        except OSError:
            continue
        version = "%d.%s" % (int(bcd[:2], 16), bcd[2:])
        last = bcd[-1]
        variant = last if last in ("b", "c") else "standard"
        info = {"product": product, "version": version, "variant": variant,
                "upsamples": variant == "c"}
        break
    FIRMWARE.update({"t": time.time(), "info": info})
    return info


# ---------------- Queue and album art proxy ----------------

ART = {"url": "", "bytes": b"", "type": "image/jpeg"}
ART_LOCK = threading.Lock()


def volumio_json(url, timeout=3):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


UPNEXT = {"key": None, "t": 0, "result": None}
UPNEXT_REFRESH = 120        # also re-check the queue this often, in case it was edited


def up_next(state, count=2):
    """Return the next tracks in Volumio's queue.

    Fetching the queue is heavy for Volumio with long playlists, so it's only
    fetched when the track changes (or every couple of minutes), not on every
    page update.
    """
    if state.get("random"):
        return {"shuffle": True, "tracks": []}
    key = (state.get("artist"), state.get("title"), state.get("album"), state.get("position"),
           bool(state.get("repeat")), count)
    now = time.time()
    if UPNEXT["key"] == key and UPNEXT["result"] is not None and now - UPNEXT["t"] < UPNEXT_REFRESH:
        return UPNEXT["result"]
    result = _fetch_up_next(state, count)
    UPNEXT.update({"key": key, "t": now, "result": result})
    return result


def _fetch_up_next(state, count):
    try:
        queue = volumio_json(VOLUMIO_QUEUE).get("queue", [])
    except Exception:
        return {"shuffle": False, "tracks": []}
    pos = state.get("position")
    if not isinstance(pos, int):
        return {"shuffle": False, "tracks": []}
    upcoming = queue[pos + 1:pos + 1 + count]
    if state.get("repeat") and len(upcoming) < count:
        upcoming += queue[:count - len(upcoming)]
    return {"shuffle": False, "tracks": [
        {"title": t.get("name") or t.get("title") or "", "artist": t.get("artist") or ""}
        for t in upcoming]}


IDLE_ART = {"url": "", "bytes": b"", "type": "image/jpeg"}


def get_art(idle=False):
    """Fetch the current album art so the page can read its colours."""
    slot = IDLE_ART if idle else ART
    with ART_LOCK:
        url, cached, ctype = slot["url"], slot["bytes"], slot["type"]
    if not url:
        return None, None
    if cached:
        return cached, ctype
    req = urllib.request.Request(url, headers={"User-Agent": "VolumioNowPlaying/1.0"})
    with urllib.request.urlopen(req, timeout=5) as r:
        data = r.read()
        ctype = r.headers.get("Content-Type") or "image/jpeg"
    with ART_LOCK:
        if slot["url"] == url:
            slot["bytes"], slot["type"] = data, ctype
    return data, ctype


# ---------------- Band logos (Fanart.tv) ----------------
# Most artists don't have one, so a miss is cached too - otherwise every poll
# for an artist with no logo would retry both lookups forever.

LOGO_RETRY = 5 * 60          # seconds before retrying a failed logo lookup


class BandLogos:
    def __init__(self, api_key):
        self.api_key = api_key
        self.lock = threading.Lock()
        self.cache = {}              # artist (lowercased) -> {"url", "mbid", "bytes", "type"}
        self.pending = set()
        self.retry_after = {}        # artist -> when a failed lookup may run again
        self.error = ""
        self.last_wikidata = {}
        self.cache_file = os.path.join(HERE, "band_logos.json")
        self._load_cache()

    def _load_cache(self):
        try:
            with open(self.cache_file) as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        with self.lock:
            for k, v in data.items():
                self.cache[k] = {"url": v.get("url", ""), "mbid": v.get("mbid", ""),
                                 "bytes": b"", "type": v.get("type", "image/png")}

    def _save_cache(self):
        with self.lock:
            data = {k: {"url": v["url"], "mbid": v["mbid"], "type": v["type"]}
                    for k, v in self.cache.items()}
        tmp = self.cache_file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, self.cache_file)

    def lookup(self, artist):
        """Non-blocking: returns {"url": ...} once a logo is known, else None
        (including while the first lookup for this artist is still in flight)."""
        if not LOGOS_ENABLED or not self.api_key or not artist:
            return None
        key = artist.strip().lower()
        if not key or key in LOGO_SKIP:
            return None
        with self.lock:
            entry = self.cache.get(key)
            if entry is None and key not in self.pending and time.time() >= self.retry_after.get(key, 0):
                self.pending.add(key)
                threading.Thread(target=self._fetch, args=(artist, key), daemon=True).start()
        if entry and entry.get("url"):
            # Same trick as the album art endpoint: a version tied to the
            # actual resolved image URL, so the browser's own 24h cache (set
            # below in do_GET) gets busted whenever that changes - otherwise
            # a cleared-and-relooked-up logo would keep showing the old one.
            v = abs(hash(entry["url"])) % 100000000
            return {"url": "/api/logo?a=%s&v=%d" % (urllib.parse.quote(key), v),
                    "replace": LOGO_MODE == "instead" and key not in LOGO_KEEP_NAME}
        return None

    def _fetch(self, artist, key):
        # A definitive "no logo" (no MusicBrainz match, or Fanart.tv has no
        # entry at all) is cached so it's only ever looked up once. A transient
        # failure (rate limiting, a 5xx, a timeout) is NOT cached, so the next
        # poll while this artist is still playing just tries again.
        transient = False
        url, data, ctype = "", b"", "image/png"
        try:
            # Wikidata's "logo image" property, when an artist has one, is
            # usually the actual official logo rather than fan art - try it
            # first (it swallows its own errors, so a MusicBrainz/Fanart.tv
            # hiccup below can't lose a Wikidata result already found) and
            # only fall back to Fanart.tv's (crowd-sourced, so sometimes a
            # painted interpretation rather than the real thing).
            mbid, name = self._resolve_artist(artist)
            candidates = []
            wd = self._find_wikidata_logo(name)
            if wd:
                candidates.append(wd)
            candidates += self._find_logo_urls(mbid) if mbid else []
            # More than one candidate, and some are bad/corrupted uploads or
            # too small - try each in order until one actually decodes well.
            for cand in candidates:
                try:
                    cand_data, cand_type = self._download(cand)
                except urllib.error.HTTPError as e:
                    if e.code == 429 or e.code >= 500:
                        transient = True
                    continue
                except Exception:
                    transient = True
                    continue
                if self._looks_valid(cand_data):
                    url, data, ctype = cand, cand_data, cand_type
                    break
            if url:
                transient = False
            elif self.last_wikidata.get("failed"):
                transient = True
            if candidates and not url:
                self.error = "%s: %d logo image(s) found, all looked broken" % (artist, len(candidates))
            else:
                self.error = ""
        except urllib.error.HTTPError as e:
            self.error = "%s: HTTP %s" % (artist, e.code)
            transient = e.code in (429, 500, 502, 503, 504)
            mbid = None
        except Exception as e:
            self.error = "%s: %s" % (artist, e)
            transient = True        # URLError, timeout, bad JSON, etc.
            mbid = None
        if not transient:
            with self.lock:
                self.cache[key] = {"url": url, "mbid": mbid or "", "bytes": data, "type": ctype}
            self._save_cache()
        with self.lock:
            if transient:
                self.retry_after[key] = time.time() + LOGO_RETRY
            self.pending.discard(key)

    def _resolve_artist(self, artist):
        """The MusicBrainz ID and the name to look logos up under. A track
        with several artists arrives as one string ("Jason Isbell and the 400
        Unit, Jason Isbell"), which matches nobody, so when the whole string
        isn't an exact match for one artist, the first name is used instead.
        A real name with a comma in it (Crosby, Stills, Nash & Young) is an
        exact match, so it's kept whole."""
        mbid, exact = self._find_mbid(artist)
        if not exact and "," in artist:
            first = artist.split(",")[0].strip()
            if first:
                time.sleep(1.1)              # MusicBrainz allows 1 request a second
                first_mbid, _ = self._find_mbid(first)
                if first_mbid:
                    return first_mbid, first
        return mbid, artist

    def _find_mbid(self, artist):
        """(id, exact): exact is True when the name matched exactly."""
        url = ("https://musicbrainz.org/ws/2/artist/?query=artist:%s&fmt=json&limit=5"
               % urllib.parse.quote(artist))
        req = urllib.request.Request(url, headers={
            "User-Agent": "VolumioNowPlaying/1.0 (https://github.com/roughtfish)"})
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read().decode("utf-8"))
        artists = data.get("artists") or []
        if not artists:
            return None, False
        # MusicBrainz ranks by score already; prefer an exact name match if one
        # exists among the top hits, otherwise take the top result.
        for a in artists:
            if (a.get("name") or "").strip().lower() == artist.strip().lower():
                return a.get("id"), True
        return artists[0].get("id"), False

    def _find_wikidata_logo(self, artist):
        """The artist's Wikidata "logo image" (property P154), when one is
        recorded - usually the real official logo, same as on their Wikipedia
        page. Best-effort: any failure here just means falling through to
        Fanart.tv, same as if this returned nothing. self.last_wikidata keeps
        a trace of what happened, for /api/logos to show."""
        info = {"artist": artist, "qid": None, "filename": None, "error": ""}
        try:
            search_url = ("https://www.wikidata.org/w/api.php?action=wbsearchentities&search=%s"
                          "&language=en&format=json&type=item&limit=5" % urllib.parse.quote(artist))
            req = urllib.request.Request(search_url, headers={
                "User-Agent": "VolumioNowPlaying/1.0 (https://github.com/roughtfish)"})
            with urllib.request.urlopen(req, timeout=8) as r:
                results = json.loads(r.read().decode("utf-8")).get("search") or []
            qid = None
            for item in results:
                if (item.get("label") or "").strip().lower() == artist.strip().lower():
                    qid = item.get("id")
                    break
            if not qid and results:
                qid = results[0].get("id")
            info["qid"] = qid
            if not qid:
                info["error"] = "no matching Wikidata item (%d candidates seen)" % len(results)
                return None
            claim_url = ("https://www.wikidata.org/w/api.php?action=wbgetclaims&entity=%s"
                        "&property=P154&format=json" % qid)
            req = urllib.request.Request(claim_url, headers={
                "User-Agent": "VolumioNowPlaying/1.0 (https://github.com/roughtfish)"})
            with urllib.request.urlopen(req, timeout=8) as r:
                claims = json.loads(r.read().decode("utf-8")).get("claims") or {}
            logo_claims = claims.get("P154") or []
            if not logo_claims:
                info["error"] = "%s has no P154 (logo image) claim" % qid
                return None
            filename = logo_claims[0]["mainsnak"]["datavalue"]["value"]
            info["filename"] = filename
            return "https://commons.wikimedia.org/wiki/Special:FilePath/" + urllib.parse.quote(filename)
        except Exception as e:
            info["error"] = str(e)
            info["failed"] = True
            return None
        finally:
            self.last_wikidata = info

    def _find_logo_urls(self, mbid):
        """All candidate logo image URLs for an artist, best first (Fanart.tv
        sorted by community likes, highest first, same as the top result shown
        on Fanart.tv's own site - the API's own array order doesn't match that,
        so the likes field has to be read and sorted explicitly)."""
        url = "https://webservice.fanart.tv/v3/music/%s?api_key=%s" % (mbid, self.api_key)
        req = urllib.request.Request(url, headers={"User-Agent": "VolumioNowPlaying/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                data = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return []          # no Fanart.tv entry for this artist at all
            raise
        scored = []
        # Both kinds, ranked together by likes. Fanart.tv stopped taking the
        # older standard "musiclogo" years ago, so most artists added since
        # only have HD ones.
        for field in ("hdmusiclogo", "musiclogo"):
            for item in data.get(field) or []:
                u = item.get("url")
                if not u:
                    continue
                try:
                    likes = int(item.get("likes") or 0)
                except (TypeError, ValueError):
                    likes = 0
                scored.append((likes, u))
        scored.sort(key=lambda t: -t[0])
        return [u for _, u in scored]

    @staticmethod
    def _download(url):
        req = urllib.request.Request(url, headers={"User-Agent": "VolumioNowPlaying/1.0"})
        with urllib.request.urlopen(req, timeout=8) as r:
            data = r.read()
            header_ctype = r.headers.get("Content-Type") or "image/png"
        # Trust the actual bytes over whatever Content-Type the server sent -
        # a mislabeled file (PNG bytes served as "image/png" when they're
        # really a JPEG, say) is served correctly, not broken, and webOS's
        # browser is stricter about a mismatched label than most.
        ctype = BandLogos._sniff_type(data) or header_ctype
        if ctype == "image/png":
            data = BandLogos._strip_png_color_chunks(data)
        return data, ctype

    @staticmethod
    def _strip_png_color_chunks(data):
        """Some PNGs carry a colour-profile chunk that older WebKit builds -
        like the one on this TV - mis-render as scrambled colour, even though
        the shape decodes fine. Dropping those ancillary chunks forces plain
        default colour handling, which costs nothing for a flat logo image."""
        sig = b"\x89PNG\r\n\x1a\n"
        if not data.startswith(sig):
            return data
        drop = (b"iCCP", b"sRGB", b"gAMA", b"cHRM", b"cICP")
        out = bytearray(sig)
        i = len(sig)
        try:
            while i < len(data):
                length = int.from_bytes(data[i:i + 4], "big")
                ctype = data[i + 4:i + 8]
                end = i + 12 + length        # length(4) + type(4) + data + crc(4)
                if ctype not in drop:
                    out += data[i:end]
                i = end
                if ctype == b"IEND":
                    break
        except Exception:
            return data
        return bytes(out)

    @staticmethod
    def _sniff_type(data):
        if b"<svg" in data[:600]:
            return "image/svg+xml"
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return "image/png"
        if data[:2] == b"\xff\xd8":
            return "image/jpeg"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "image/webp"
        if data[:3] == b"GIF":
            return "image/gif"
        return None

    def get_image(self, key):
        with self.lock:
            entry = self.cache.get(key)
        if not entry or not entry.get("url"):
            return None, None
        if entry.get("bytes"):
            return entry["bytes"], entry["type"]
        # Known-good URL but no bytes in memory (e.g. just restarted) - refetch
        # it, with the same sanity check in case the remote file has changed.
        try:
            data, ctype = self._download(entry["url"])
        except Exception:
            return None, None
        if not self._looks_valid(data):
            self.error = "hid a corrupted logo image (%s)" % key
            with self.lock:
                if key in self.cache and self.cache[key]["url"] == entry["url"]:
                    self.cache[key]["url"] = ""
                    self.cache[key]["bytes"] = b""
            self._save_cache()
            return None, None
        with self.lock:
            if key in self.cache and self.cache[key]["url"] == entry["url"]:
                self.cache[key]["bytes"] = data
                self.cache[key]["type"] = ctype
        return data, ctype

    @staticmethod
    def _looks_valid(data):
        """A cheap completeness/sanity check, not a full decode - good enough
        to catch a truncated download, an obviously broken file, or one so
        small it would only ever look blurry stretched up to logo size."""
        if not data or len(data) < 300:
            return False
        if b"<svg" in data[:600]:            # Wikimedia logos are often SVG
            return b"</svg>" in data[-300:] or b"</svg>" in data
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            if not data.rstrip(b"\r\n\x00").endswith(b"IEND\xaeB`\x82"):
                return False
            dims = BandLogos._png_dimensions(data)
            if dims and min(dims) < 60:
                return False
            return True
        if data[:2] == b"\xff\xd8":                      # JPEG
            return data.rstrip(b"\r\n\x00").endswith(b"\xff\xd9")
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return True
        if data[:3] == b"GIF":
            return True
        return True     # unrecognised format - don't block on a guess

    @staticmethod
    def _png_dimensions(data):
        try:
            if data[12:16] != b"IHDR":
                return None
            return (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"))
        except Exception:
            return None

    def debug(self):
        with self.lock:
            return {"enabled": bool(self.api_key), "switched_on": LOGOS_ENABLED,
                    "cached_artists": len(self.cache),
                    "with_logo": sum(1 for v in self.cache.values() if v.get("url")),
                    "error": self.error,
                    "last_wikidata": self.last_wikidata,
                    "cache": {k: {"url": v.get("url", ""), "mbid": v.get("mbid", "")}
                             for k, v in self.cache.items()}}


BAND_LOGOS = BandLogos(FANART_API_KEY)


BITPERFECT = {"key": None, "src": None, "since": 0}
BITPERFECT_GRACE = 8     # seconds before showing "Bit-perfect" or "Being resampled"


# ---------------- Health summary (status dot on the page) ----------------

STARTED = time.time()
PROBLEM_WINDOW = 15 * 60      # a failure counts as a problem for 15 minutes


def health():
    now = time.time()
    problems = []
    if DISCOGS.user:
        if DISCOGS.coll_failed_at and now - DISCOGS.coll_failed_at < PROBLEM_WINDOW:
            problems.append("Discogs: can't load your collection")
        elif not DISCOGS.releases and now - STARTED > 180:
            problems.append("Discogs: no records loaded")
    if LASTFM.ready and LASTFM.failed_at and now - LASTFM.failed_at < PROBLEM_WINDOW:
        problems.append("%s: lookups failing" % LASTFM.source_name)
    if DATA_SOURCE == "lastfm" and LASTFM_ON and CONFIG.get("lastfm_scrobble", True) and LASTFM_KEY and LASTFM_SECRET and not LASTFM_SESSION:
        problems.append("Scrobbling: not connected")
    elif SCROBBLER.enabled and SCROBBLER.error_at and now - SCROBBLER.error_at < PROBLEM_WINDOW:
        problems.append("Scrobbling: " + ("sending failed" if "Scrobble" in SCROBBLER.error else "Last.fm error"))
    if STALE.problem(now):
        problems.append(STALE.problem(now))
    if not LIVE.connected and now - LIVE.down_since > 120 and now - STARTED > 120:
        problems.append("Live updates off: checking every few seconds")
    if WATCH.problem():
        problems.append(WATCH.problem())
    if TV_ENABLED and TV.status == "Error" and now - TV.last_seen < PROBLEM_WINDOW:
        problems.append("TV keep-alive: can't reach the TV")
    return {"ok": not problems, "problems": problems}


# ---------------- Lyrics ----------------
# Looks lyrics up on LRCLIB (a free, open lyrics database, no key needed), one
# track at a time, and keeps them in memory. Synced lyrics have a time on every
# line; otherwise the plain words are shown. Only used when switched on.

LRCLIB_URL = "https://lrclib.net/api"
LRC_TIME = re.compile(r"\[(\d+):(\d+)(?:[.:](\d+))?\]")


def parse_lrc(text):
    """'[01:23.45] words' lines -> sorted [[seconds, words], ...]."""
    lines = []
    for raw in (text or "").splitlines():
        m = re.match(r"^\s*((?:\[\d+:\d+(?:[.:]\d+)?\])+)(.*)$", raw)
        if not m:
            continue                        # tags such as [ar:Artist], and blank lines
        words = m.group(2).strip()
        for mm, ss, frac in LRC_TIME.findall(m.group(1)):
            sec = int(mm) * 60 + int(ss) + (int(frac) / float(10 ** len(frac)) if frac else 0.0)
            lines.append([round(sec, 2), words])
    lines.sort(key=lambda x: x[0])
    return lines


class Lyrics:
    TTL_FOUND = 7 * 24 * 3600
    TTL_NONE = 6 * 3600
    TTL_ERROR = 120
    MAX = 300
    QUEUE_MAX = 5                 # tracks skipped past don't need looking up
    PAUSE = 1.0                   # seconds between requests: LRCLIB asks for one at a time

    def __init__(self):
        self.lock = threading.Lock()
        self.cache = {}           # key -> {"t": time, "ttl": seconds, "data": {...}}
        self.queue = []
        self.fetching = None
        self.busy = False
        self.error = ""

    @staticmethod
    def _key(artist, title, album, duration):
        return (artist.strip().lower(), title.strip().lower(), (album or "").strip().lower(),
                int(duration or 0))

    def lookup(self, artist, title, album="", duration=0):
        artist, title = (artist or "").strip(), (title or "").strip()
        if not (artist and title):
            return {"status": "none"}
        key = self._key(artist, title, album, duration)
        with self.lock:
            e = self.cache.get(key)
            if e and time.time() - e["t"] < e["ttl"]:
                return e["data"]
            if key != self.fetching:
                # The track asked for last is the one playing, so it goes first
                self.queue = [q for q in self.queue if q[0] != key]
                self.queue.insert(0, (key, artist, title, album or "", int(duration or 0)))
                del self.queue[self.QUEUE_MAX:]
            if not self.busy:
                self.busy = True
                threading.Thread(target=self._work, daemon=True).start()
        return {"status": "loading"}

    def _work(self):
        while True:
            with self.lock:
                if not self.queue:
                    self.busy = False
                    return
                key, artist, title, album, duration = self.queue.pop(0)
                self.fetching = key
            try:
                data, ttl = self._find(artist, title, album, duration), None
                ttl = self.TTL_FOUND if data["status"] == "ok" else self.TTL_NONE
                self.error = ""
            except Exception as e:
                self.error = str(e)
                data, ttl = {"status": "error"}, self.TTL_ERROR
            with self.lock:
                self.cache[key] = {"t": time.time(), "ttl": ttl, "data": data}
                self.fetching = None
                while len(self.cache) > self.MAX:
                    self.cache.pop(min(self.cache, key=lambda k: self.cache[k]["t"]))
            time.sleep(self.PAUSE)

    def _get(self, path, **params):
        url = LRCLIB_URL + path + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={
            "User-Agent": "VolumioNowPlaying/%s (https://github.com/roughtfish/volumio-bitperfect-check)" % VERSION})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    @staticmethod
    def _shape(rec):
        if not rec:
            return None
        if rec.get("instrumental"):
            return {"status": "none", "instrumental": True}
        synced = parse_lrc(rec.get("syncedLyrics") or "")
        plain = (rec.get("plainLyrics") or "").strip()
        if synced:
            return {"status": "ok", "synced": synced, "plain": plain or None}
        if plain:
            return {"status": "ok", "synced": None, "plain": plain}
        return None

    def _find(self, artist, title, album, duration):
        titles = list(dict.fromkeys([title, clean_title(title)]))
        for t in titles:
            params = {"artist_name": artist, "track_name": t}
            if album:
                params["album_name"] = album
            if duration:
                params["duration"] = duration
            found = self._shape(self._get("/get", **params))
            if found:
                return found
        for t in titles:
            results = self._get("/search", track_name=t, artist_name=artist) or []
            close = [r for r in results
                     if not duration or abs((r.get("duration") or 0) - duration) <= 4]
            close.sort(key=lambda r: 0 if r.get("syncedLyrics") else 1)
            for r in close:
                found = self._shape(r)
                if found:
                    return found
        return {"status": "none"}


LYRICS = Lyrics()


# ---------------- Idle screen ----------------
# When nothing has played for a couple of minutes, suggest a record from the
# Discogs collection, changing every few minutes - or, once a day, something you
# actually scrobbled on this date in a previous year ("On This Day").

IDLE_AFTER = 120            # seconds without playback before the idle screen appears
IDLE_ROTATE = 10 * 60       # seconds between suggestions
IDLE_LOCK = threading.Lock()
IDLE = {"last_play": time.time(), "rid": None, "since": 0, "recent": [], "plays": {}, "kind": "vinyl"}

ON_THIS_DAY_YEARS = 20
ON_THIS_DAY = {"date": "", "entry": None, "fetching": False, "retry_at": 0}
ON_THIS_DAY_RETRY = 10 * 60


def _year_day_range(years_back):
    """Unix-time (start, end) covering today's calendar date, years_back years ago."""
    now = time.localtime()
    try:
        target = time.struct_time((now.tm_year - years_back, now.tm_mon, now.tm_mday,
                                    0, 0, 0, 0, 0, -1))
        start = time.mktime(target)
    except ValueError:
        return None          # e.g. Feb 29 in a year that wasn't a leap year
    return start, start + 86400, now.tm_year - years_back


def _fetch_on_this_day():
    """Look back up to ON_THIS_DAY_YEARS years for something scrobbled on this date."""
    ON_THIS_DAY["fetching"] = True
    today = time.strftime("%Y-%m-%d")
    candidates = []
    failed = False
    try:
        for years_back in range(1, ON_THIS_DAY_YEARS + 1):
            rng = _year_day_range(years_back)
            if not rng:
                continue
            start, end, year = rng
            if DATA_SOURCE == "koito":
                try:
                    rows = KOITO.day_tracks(start, end)
                except Exception as e:
                    KOITO.error = "on this day: %s" % e
                    failed = True
                    continue
                for artist, album, title in rows:
                    candidates.append({"artist": artist, "album": album, "title": title,
                                       "years_ago": years_back, "year": year})
                continue
            try:
                data = LASTFM._call("user.getRecentTracks",
                                     **{"from": int(start), "to": int(end), "limit": 50})
            except Exception:
                failed = True
                continue
            tracks = (data.get("recenttracks") or {}).get("track") or []
            if isinstance(tracks, dict):
                tracks = [tracks]
            for tr in tracks:
                if (tr.get("@attr") or {}).get("nowplaying"):
                    continue
                artist = (tr.get("artist") or {}).get("#text") or ""
                album = (tr.get("album") or {}).get("#text") or ""
                title = tr.get("name") or ""
                if artist and title:
                    candidates.append({"artist": artist, "album": album, "title": title,
                                       "years_ago": years_back, "year": year})
        ON_THIS_DAY["entry"] = random.choice(candidates) if candidates else None
    except Exception:
        failed = True
    finally:
        if failed and not candidates:
            ON_THIS_DAY["retry_at"] = time.time() + ON_THIS_DAY_RETRY
        else:
            ON_THIS_DAY["date"] = today
        ON_THIS_DAY["fetching"] = False


def on_this_day_info():
    """Cached per calendar day; kicks off a background fetch once a day."""
    today = time.strftime("%Y-%m-%d")
    if ON_THIS_DAY["date"] != today and not ON_THIS_DAY["fetching"] \
            and time.time() >= ON_THIS_DAY["retry_at"] and LASTFM.ready:
        threading.Thread(target=_fetch_on_this_day, daemon=True).start()
    entry = ON_THIS_DAY["entry"]
    if not entry or ON_THIS_DAY["date"] != today:
        return None
    return dict(entry)


def idle_album_plays(rid, artist, title):
    """Look up how often you've played the suggested album (in the background)."""
    try:
        count = LASTFM.album_plays(artist, title)
    except Exception:
        count = None
    with IDLE_LOCK:
        IDLE["plays"][rid] = count


def idle_info(state):
    now = time.time()
    with IDLE_LOCK:
        if state.get("status") == "play":
            IDLE["last_play"] = now
            IDLE["rid"] = None              # pick a fresh record next time
            return {"active": False}
        last_play = IDLE["last_play"]
    if now - last_play < IDLE_AFTER:
        return {"active": False}

    with DISCOGS.lock:
        releases = list(DISCOGS.releases)
    vinyl = [r for r in releases if is_vinyl(r)] or releases
    onthisday = on_this_day_info()
    if not vinyl and not onthisday:
        return {"active": False}            # nothing to show: keep the normal paused view

    with IDLE_LOCK:
        rotate_due = IDLE["since"] == 0 or now - IDLE["since"] > IDLE_ROTATE
        if rotate_due:
            IDLE["since"] = now
            if onthisday and vinyl:
                IDLE["kind"] = "onthisday" if IDLE.get("kind") != "onthisday" else "vinyl"
            else:
                IDLE["kind"] = "onthisday" if onthisday else "vinyl"
        kind = IDLE.get("kind", "vinyl")

    if kind == "onthisday" and onthisday:
        return {"active": True, "kind": "onthisday", "title": onthisday["title"],
                "artist": onthisday["artist"], "album": onthisday["album"],
                "years_ago": onthisday["years_ago"], "year": onthisday["year"]}

    if not vinyl:
        return {"active": False}

    with IDLE_LOCK:
        need_pick = rotate_due or IDLE["rid"] is None or not any(r["id"] == IDLE["rid"] for r in vinyl)
        if need_pick:
            fresh = [r for r in vinyl if r["id"] not in IDLE["recent"]] or vinyl
            pick = random.choice(fresh)
            IDLE["rid"] = pick["id"]
            IDLE["recent"] = (IDLE["recent"] + [pick["id"]])[-30:]
        rid = IDLE["rid"]
        fetch_plays = need_pick and LASTFM.ready and rid not in IDLE["plays"]
        plays = IDLE["plays"].get(rid)

    if need_pick:
        cover = pick.get("cover") or ""
        if "spacer.gif" in cover:
            cover = ""
        with ART_LOCK:
            IDLE_ART.update({"url": cover, "bytes": b"", "type": "image/jpeg"})
        if fetch_plays:
            threading.Thread(target=idle_album_plays, daemon=True,
                             args=(rid, ", ".join(pick["artists"]), pick["title"])).start()

    r = next(x for x in vinyl if x["id"] == rid)
    details = [str(b) for b in (r.get("year"), r.get("format")) if b]
    if plays is None:
        plays_text = ""
    elif plays == 0:
        plays_text = "You haven't scrobbled this album yet"
    else:
        plays_text = "%s play%s of this album on %s" % ("{:,}".format(plays), "" if plays == 1 else "s",
                                                          LASTFM.source_name)
    with ART_LOCK:
        has_cover = bool(IDLE_ART["url"])
    return {
        "active": True,
        "kind": "vinyl",
        "title": r["title"],
        "artist": ", ".join(r["artists"]),
        "details": " \u00b7 ".join(details),
        "added": format_added(r.get("added")),
        "plays": plays_text,
        "cover": ("/api/art?idle=%d" % r["id"]) if has_cover else "",
        "count": len(vinyl),
    }


# ---------------- Shared Volumio state ----------------
# One background check asks Volumio what's playing every few seconds; the pages,
# the scrobbler and the scrobble watcher all read that shared copy instead of
# asking Volumio themselves.

STATE_POLL = 3               # seconds between checks of Volumio
STATE_MAX_AGE = 2 * STATE_POLL
LIVE_POLL = 30               # while Volumio is announcing changes, just check now and then
LIVE_MAX_AGE = LIVE_POLL + 10
RECHECK_AFTER = (1.5, 4)     # seconds after a new track to ask Volumio again for the settled position

# Every change (from Volumio, or a scrobble confirmation) bumps this, so pages
# listening at /api/events can update at once.
CHANGES = {"n": 0}
CHANGED = threading.Condition()


def announce_change():
    with CHANGED:
        CHANGES["n"] += 1
        CHANGED.notify_all()


class VolumioState:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = None
        self.t = 0
        self.requests = 0        # how many times Volumio has been asked (see /api/scrobble)

    def _fetch(self):
        with urllib.request.urlopen(VOLUMIO_API, timeout=3) as r:
            state = json.loads(r.read().decode("utf-8"))
        with self.lock:
            before = self.state
            self.state, self.t = state, time.time()
            self.requests += 1
        # Without live updates, still tell listening pages when a check spots a change
        keys = ("status", "title", "artist", "album", "position")
        if before is None or any(before.get(k) != state.get(k) for k in keys):
            announce_change()
        return state

    def pushed(self, state):
        """Volumio announced a change over the live connection."""
        if isinstance(state, dict):
            keys = ("title", "artist", "album", "position")
            with self.lock:
                before = self.state
                self.state, self.t = state, time.time()
            announce_change()
            # Volumio can announce a new track before it has reset the position,
            # so ask again once it has settled and pass the correction on.
            if before is not None and any(before.get(k) != state.get(k) for k in keys):
                for delay in RECHECK_AFTER:
                    t = threading.Timer(delay, self._recheck)
                    t.daemon = True
                    t.start()

    def _recheck(self):
        try:
            self._fetch()
            announce_change()
        except Exception:
            pass

    def position(self, state):
        """The playing position in milliseconds, allowing for how old the report is."""
        seek = state.get("seek") or 0
        if state.get("status") == "play":
            with self.lock:
                age = time.time() - self.t if state is self.state else 0
            if 0 < age < 120:
                seek += int(age * 1000)
            duration = (state.get("duration") or 0) * 1000
            if duration:
                seek = min(seek, duration)
        return seek

    def get(self):
        """The latest state, asking Volumio only if the shared copy is too old."""
        with self.lock:
            state, age = self.state, time.time() - self.t
        # A negative age means the clock went backwards (e.g. a time sync), so ask again
        max_age = LIVE_MAX_AGE if LIVE.connected else STATE_MAX_AGE
        if state is not None and 0 <= age < max_age:
            return state
        return self._fetch()

    def start(self):
        def loop():
            while True:
                try:
                    self._fetch()
                except Exception:
                    pass
                time.sleep(LIVE_POLL if LIVE.connected else STATE_POLL)
        threading.Thread(target=loop, daemon=True).start()


# ---------------- Live updates from Volumio ----------------
# Volumio's own web interface keeps a socket.io connection open and Volumio
# announces every change on it ("pushState"). We do the same. Both the older
# (Engine.IO 3, socket.io 2) and newer (Engine.IO 4, socket.io 3+) protocols are
# supported. If the live connection fails, everything carries on with regular
# checks, and it keeps trying to reconnect.

VOLUMIO_SOCKET = "ws://localhost:3000/socket.io/?EIO=%d&transport=websocket"


def parse_eio(packet):
    """Split an Engine.IO/socket.io text packet into (kind, event name, data).

    kind is one of: open, ping, pong, connect, disconnect, event, other.
    """
    if not packet:
        return "other", None, None
    if packet[0] == "0":
        try:
            return "open", None, json.loads(packet[1:] or "{}")
        except ValueError:
            return "open", None, {}
    if packet == "2" or packet.startswith("2probe"):
        return "ping", None, None
    if packet.startswith("3"):
        return "pong", None, None
    if packet.startswith("40"):
        return "connect", None, None
    if packet.startswith("41") or packet.startswith("1"):
        return "disconnect", None, None
    if packet.startswith("42"):
        body = packet[2:]
        i = 0
        while i < len(body) and body[i].isdigit():   # optional acknowledgement id
            i += 1
        try:
            msg = json.loads(body[i:])
        except ValueError:
            return "other", None, None
        if isinstance(msg, list) and msg:
            return "event", msg[0], (msg[1] if len(msg) > 1 else None)
    return "other", None, None


class VolumioLive:
    def __init__(self):
        self.connected = False
        self.protocol = ""
        self.pushes = 0
        self.last_push = 0
        self.error = ""
        self.down_since = time.time()
        self.send_lock = threading.Lock()
        self.preferred = 3

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _send(self, ws, text):
        with self.send_lock:
            ws.send(text)

    def _run(self):
        wait = 5
        while True:
            for eio in (self.preferred, 7 - self.preferred):     # 3 then 4, or 4 then 3
                try:
                    self._session(eio)
                    wait = 5
                except Exception as e:
                    self.error = "socket.io v%d: %s" % (2 if eio == 3 else 4, e)
                if self.connected:
                    self.connected = False
                    self.down_since = time.time()
            time.sleep(wait)
            wait = min(wait * 2, 60)

    def command(self, name):
        """Send a command to Volumio over the live connection (e.g. "reboot")."""
        ws = getattr(self, "ws", None)
        if not self.connected or ws is None:
            raise IOError("The live connection to Volumio isn't available right now.")
        self._send(ws, "42" + json.dumps([name]))

    def _session(self, eio):
        ws = WebSocket(VOLUMIO_SOCKET % eio, timeout=10)
        self.ws = ws
        try:
            kind, _, info = parse_eio(ws.recv())
            if kind != "open":
                raise IOError("unexpected greeting from Volumio")
            interval = (info.get("pingInterval") or 25000) / 1000.0
            timeout = (info.get("pingTimeout") or 20000) / 1000.0
            if eio == 4:
                self._send(ws, "40")                  # join the default namespace
            ws.sock.settimeout(interval + timeout + 10)
            alive = {"on": True}
            if eio == 3:                                # the client pings in Engine.IO 3
                def pinger():
                    while alive["on"]:
                        time.sleep(interval)
                        try:
                            self._send(ws, "2")
                        except Exception:
                            return
                threading.Thread(target=pinger, daemon=True).start()
            try:
                while True:
                    kind, name, data = parse_eio(ws.recv())
                    if kind == "ping":
                        self._send(ws, "3")             # the server pings in Engine.IO 4
                    elif kind == "connect" and not self.connected:
                        self.connected = True
                        self.protocol = "socket.io v%d" % (2 if eio == 3 else 4)
                        self.preferred = eio
                        self.error = ""
                        self._send(ws, '42["getState"]')
                    elif kind == "disconnect":
                        raise IOError("Volumio closed the connection")
                    elif kind == "event" and name == "pushState":
                        self.pushes += 1
                        self.last_push = time.time()
                        VOLUMIO.pushed(data)
            finally:
                alive["on"] = False
        finally:
            ws.close()

    def debug(self):
        return {"connected": self.connected, "protocol": self.protocol, "changes_announced": self.pushes,
                "last_change": time.strftime("%H:%M:%S", time.localtime(self.last_push)) if self.last_push else "",
                "error": "" if self.connected else self.error}


LIVE = VolumioLive()


# ---------------- Stuck-Volumio warning ----------------
# Compares what Volumio says with what's actually reaching the DAC, read from the
# audio hardware. The track position isn't used, because Tidal Connect can report
# a position that doesn't move for a while.

STALE_AFTER = 30             # seconds a mismatch must last before warning
FLIP_WINDOW = 60             # seconds in which repeated track flipping counts
FLIP_LIMIT = 3               # returns to a recent track within the window that count as flipping


def dac_running():
    """True if sound is being sent to the DAC right now (not just an open, paused connection)."""
    for path in sorted(glob.glob("/proc/asound/card*/pcm*p/sub0/status")):
        try:
            with open(path) as f:
                if re.search(r"^state:\s*RUNNING", f.read(), re.M):
                    return True
        except OSError:
            continue
    return False


class StaleWatch:
    TICK = 5

    def __init__(self):
        self.mismatch = None         # which mismatch is happening, if any
        self.mismatch_since = 0
        self.titles = []             # (time, track) as Volumio reported them
        self.flipping_until = 0

    def start(self):
        def loop():
            while True:
                time.sleep(self.TICK)
                try:
                    self.check(VOLUMIO.get(), dac_running(), time.time())
                except Exception:
                    pass
        threading.Thread(target=loop, daemon=True).start()

    def check(self, state, running, now):
        status = state.get("status")
        track = (state.get("artist") or "", state.get("title") or "")

        # 1 and 2: Volumio and the DAC disagree about whether music is playing
        if status == "play" and not running:
            kind = "silent"
        elif running and status in ("stop", "pause"):
            kind = "stale"
        else:
            kind = None
        if kind != self.mismatch:
            self.mismatch, self.mismatch_since = kind, now

        # 3: the reported track keeps flipping back to one it just left
        if track[1] and (not self.titles or self.titles[-1][1] != track):
            recent = [t for when, t in self.titles if now - when <= FLIP_WINDOW]
            self.titles.append((now, track))
            if track in recent:
                returns = sum(1 for i in range(1, len(self.titles))
                              if now - self.titles[i][0] <= FLIP_WINDOW
                              and self.titles[i][1] in [t for _, t in self.titles[:i]])
                if returns >= FLIP_LIMIT:
                    self.flipping_until = now + 2 * FLIP_WINDOW
        self.titles = [(w, t) for w, t in self.titles if now - w <= FLIP_WINDOW]

    def problem(self, now=None):
        now = now or time.time()
        if self.mismatch and now - self.mismatch_since >= STALE_AFTER:
            if self.mismatch == "silent":
                return "Volumio says it's playing, but nothing is reaching the DAC. Try restarting Volumio"
            return "Volumio's details look stuck (music is playing but it says stopped). Try restarting Volumio"
        if now < self.flipping_until:
            return "Volumio keeps flipping between tracks. Try restarting Volumio"
        return ""


STALE = StaleWatch()


VOLUMIO = VolumioState()


# File formats Volumio can report, in "codec" (Tidal Connect) or "trackType" (local
# files). Anything else, such as the service name "tidal", isn't a format, so nothing
# extra is shown.
FORMAT_LABELS = {
    "flac": "FLAC", "alac": "ALAC", "wav": "WAV", "aiff": "AIFF", "aif": "AIFF",
    "mp3": "MP3", "aac": "AAC", "m4a": "AAC", "ogg": "Ogg Vorbis", "vorbis": "Ogg Vorbis",
    "opus": "Opus", "wv": "WavPack", "wavpack": "WavPack", "ape": "APE",
    "dsf": "DSF", "dff": "DFF", "dsd": "DSD",
}


def source_format(state):
    for field in ("codec", "trackType"):
        label = FORMAT_LABELS.get(str(state.get(field) or "").strip().lower())
        if label:
            return label
    return ""


DSD_RATES = (64, 128, 256, 512, 1024)       # DSD64 = 2.8224 MHz, and so on


def dsd_multiple(state):
    """The DSD rate of the source (64, 128, 256...), 0 if it is DSD but the rate is
    unknown, or None if the source isn't DSD."""
    kinds = (str(state.get("trackType") or "").lower(), str(state.get("codec") or "").lower())
    rate = str(state.get("samplerate") or "").lower()
    is_dsd = any(k in ("dsf", "dff", "dsd") for k in kinds) or "dsd" in rate
    mhz = None
    m = re.search(r"([\d.]+)\s*mhz", rate)
    if m:
        mhz = float(m.group(1))
    else:
        m = re.search(r"([\d.]+)\s*khz", rate)
        if m and float(m.group(1)) >= 2000:          # e.g. "2822.4 kHz" can only be DSD
            mhz = float(m.group(1)) / 1000.0
    if mhz:
        is_dsd = True
    if not is_dsd:
        return None
    m = re.search(r"dsd\s*(\d+)", rate)
    if m and int(m.group(1)) in DSD_RATES:
        return int(m.group(1))
    if mhz:
        return min(DSD_RATES, key=lambda r: abs(r - mhz / 2.8224 * 64))
    return 0


def source_info(state, src_khz, src_depth):
    dsd = dsd_multiple(state)
    if dsd is not None:
        quality = ("DSD%d (%.1f MHz)" % (dsd, dsd * 0.0441)) if dsd else "DSD"
    else:
        quality = ("%s kHz / %s-bit" % (fmt_khz(src_khz), int(src_depth) if src_depth else "?")
                   if src_khz else (state.get("samplerate") or ""))
    fmt = source_format(state)
    label = (fmt + " \u00b7 " + quality) if fmt and quality else (fmt or quality)
    return {"label": label, "format": fmt}


def buy_qr(state):
    """The "scan to buy" QR code for a record you don't own, if switched on."""
    if not BUY_QR or state.get("status") != "play":
        return None
    vinyl = DISCOGS.lookup(state.get("artist"), state.get("album"), state.get("title")) or {}
    if vinyl.get("level") != "notowned":
        return None
    link = DISCOGS.buy_link(state.get("artist"), state.get("album"))
    if not link:
        return None
    svg = qr_svg(link["url"])
    return {"svg": svg, "price": link["price"], "url": link["url"]} if svg else None


def get_status(host):
    status = {"ok": True, "build": BUILD_ID}
    try:
        state = VOLUMIO.get()
    except Exception:
        return {"ok": False, "error": "Could not reach Volumio"}

    art = state.get("albumart") or ""
    if art.startswith("/"):
        art = "http://localhost:3000%s" % art
    with ART_LOCK:
        changed = art != ART["url"]
        if changed:
            ART.update({"url": art, "bytes": b"", "type": "image/jpeg"})
    if changed and art:
        # Fetch it now, in the background, so it's already cached by the time
        # the page asks for it a moment later - avoids a visible load delay.
        threading.Thread(target=get_art, daemon=True).start()
    # The page loads the art through this server, so it can read its colours
    art_page = "/api/art?v=%d" % (abs(hash(art)) % 100000000) if art else ""

    src_khz = parse_number(state.get("samplerate"))
    src_depth = parse_number(state.get("bitdepth"))
    dac = read_dac()

    match = None
    src_dsd = dsd_multiple(state)
    if src_dsd is not None:
        # DSD source: native DSD at the same rate is bit-perfect. If the DAC gets
        # ordinary PCM, it could be DSD wrapped as DoP (fine) or converted to PCM
        # (not), and the two look the same from here, so no verdict is given.
        if dac and dac.get("dsd"):
            match = (not src_dsd) or dac["dsd"] == src_dsd
        elif dac and dac["rate_khz"] is not None:
            match = "pcm"
    elif dac and src_khz and dac["rate_khz"] is not None:
        match = abs(dac["rate_khz"] - src_khz) < 0.05 and (
            not src_depth or not dac["depth"] or int(src_depth) == dac["depth"]
        )

    # Grace period: Volumio can report a default source format for the first few
    # seconds of a track. Wait until the track and its source details have been
    # stable for a few seconds before giving a verdict.
    now = time.time()
    bp_key = (state.get("artist"), state.get("title"), state.get("album"))
    bp_src = (src_khz, src_depth)
    if bp_key != BITPERFECT["key"] or bp_src != BITPERFECT["src"]:
        BITPERFECT.update({"key": bp_key, "src": bp_src, "since": now})
    if match is not None and now - BITPERFECT["since"] < BITPERFECT_GRACE:
        match = None

    # Volumio sometimes reports a hi-res track as CD quality (44.1 kHz / 16-bit).
    # CD quality can't become more at the DAC without resampling, so when the DAC
    # receives more than that, the source figure is the one that's wrong.
    if match is False and src_khz is not None and abs(src_khz - 44.1) < 0.05 \
            and (not src_depth or int(src_depth) == 16) \
            and (dac["rate_khz"] > 44.15 or (dac["depth"] or 0) > 16):
        match = "unconfirmed"

    PLAYER["status"] = state.get("status") or ""
    status["version"] = VERSION
    status.update({
        "status": state.get("status"),
        "title": state.get("title") or "",
        "artist": state.get("artist") or "",
        "album": state.get("album") or "",
        "albumart": art_page,
        "upnext": up_next(state),
        "firmware": dac_firmware(),
        "health": health(),
        "idle": idle_info(state),
        "lyrics": {"enabled": LYRICS_ON, "offset": LYRICS_OFFSET},
        "history_source": LASTFM.source_name,
        "buy": buy_qr(state),
        "scrobble_event": WATCH.last_event,
        "live": LIVE.connected,
        "toast": {"seconds": TOAST_SECONDS, "until_next": TOAST_UNTIL_NEXT},
        "cover": {"style": COVER_STYLE, "pixel_blocks": PIXEL_BLOCKS, "vinyl_when_owned": VINYL_WHEN_OWNED,
                  "pixel_gap": PIXEL_GAP},
        "seek": VOLUMIO.position(state),             # milliseconds, allowing for its age
        "seek_raw": state.get("seek") or 0,          # exactly as Volumio reported it
        "duration": state.get("duration") or 0,     # seconds
        "service": state.get("service") or "",
        "source": source_info(state, src_khz, src_depth),
        "dac": dac,
        "bitperfect": match,
        "vinyl": DISCOGS.lookup(state.get("artist"), state.get("album"), state.get("title")),
        "lastfm": LASTFM.lookup(state.get("artist"), state.get("album"), state.get("title")),
        "logo": BAND_LOGOS.lookup(state.get("artist")),
        "refresh": REFRESH_SECONDS,
    })
    return status


PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Now playing</title>
<link id="favicon" rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'%3E%3Ctext y='.9em' font-size='90'%3E%F0%9F%8E%B5%3C/text%3E%3C/svg%3E">
<style>
  html { background: #0b0b0d; }
  :root { --accent: #9fb4ff; }
  html, body { margin: 0; height: 100%; color: #f2f2f2;
    font-family: "Segoe UI", Roboto, Helvetica, Arial, sans-serif; overflow: hidden; }
  #bg { position: fixed; inset: 0; top: 0; left: 0; right: 0; bottom: 0;
    background-size: cover; background-position: center;
    filter: blur(60px) brightness(0.35); transform: scale(1.2); transition: background-image 1s;
    -webkit-animation: drift 90s ease-in-out infinite alternate;
    animation: drift 90s ease-in-out infinite alternate; }
  @-webkit-keyframes drift {
    0%   { -webkit-transform: scale(1.2) translate(0, 0) rotate(0deg); }
    50%  { -webkit-transform: scale(1.35) translate(-3%, 2%) rotate(3deg); }
    100% { -webkit-transform: scale(1.25) translate(3%, -2%) rotate(-2deg); }
  }
  @keyframes drift {
    0%   { transform: scale(1.2) translate(0, 0) rotate(0deg); }
    50%  { transform: scale(1.35) translate(-3%, 2%) rotate(3deg); }
    100% { transform: scale(1.25) translate(3%, -2%) rotate(-2deg); }
  }
  #wrap { position: relative; display: flex; align-items: center; height: 100%;
    padding: 0 6vw; box-sizing: border-box; transition: transform 20s ease-in-out; }
  #keepawake { position: fixed; top: 0; left: 0; width: 100%; height: 100%;
    object-fit: cover; z-index: -1; background: #000; }
  #art { position: relative; width: 38vw; max-width: 72vh; height: 38vw; max-height: 72vh; flex: none;
    border-radius: 1.2vw; background: #222 center / cover no-repeat;
    box-shadow: 0 2vw 5vw rgba(0,0,0,0.6), 0 0 6vw -1vw var(--accent);
    transition: box-shadow 1.5s; }
  /* Pixel art, duotone and halftone are drawn on a canvas at full size */
  #artpixel { display: none; position: absolute; top: 0; left: 0; width: 100%; height: 100%;
    border-radius: inherit; }
  #art.pixel, #art.duotone, #art.halftone { background-image: none !important; background-color: #0d0d0f; }
  #art.pixel #artpixel, #art.duotone #artpixel, #art.halftone #artpixel { display: block; }
  /* Black and white, with film grain */
  #art.bw { -webkit-filter: grayscale(1) contrast(1.15) brightness(0.95); filter: grayscale(1) contrast(1.15) brightness(0.95);
    overflow: hidden; }
  #art.bw::after { content: ""; position: absolute; top: 0; left: 0; right: 0; bottom: 0; border-radius: inherit;
    background-image: var(--grain); opacity: 0.18; pointer-events: none; }
  /* CD: the cover printed on a silver disc */
  #cd { display: none; position: absolute; top: 3%; left: 3%; width: 94%; height: 94%; border-radius: 50%;
    background: conic-gradient(from 0deg, #dcdcdc, #a8c6e8, #e6d2f0, #f2efc4, #c4ecd8, #dcdcdc, #bcd4f0,
      #f0d6e4, #e8f0c8, #dcdcdc);
    box-shadow: 0 2vw 5vw rgba(0,0,0,0.7), 0 0 6vw -1vw var(--accent);
    -webkit-animation: spin 3s linear infinite; animation: spin 3s linear infinite;
    -webkit-animation-play-state: paused; animation-play-state: paused; }
  #cd .print { position: absolute; top: 3%; left: 3%; width: 94%; height: 94%; border-radius: 50%;
    background: #333 center / cover no-repeat;
    -webkit-mask-image: radial-gradient(circle, transparent 16.5%, #000 17%);
    mask-image: radial-gradient(circle, transparent 16.5%, #000 17%); }
  #cd .hub { position: absolute; top: 34%; left: 34%; width: 32%; height: 32%; border-radius: 50%;
    background: radial-gradient(circle, #0b0b0d 21%, rgba(255,255,255,0.35) 22%, rgba(220,230,240,0.55) 60%,
      rgba(255,255,255,0.25) 61%, rgba(200,210,220,0.4) 100%); }
  #art.cd { background: transparent !important; box-shadow: none; border-radius: 50%; }
  #art.cd #cd { display: block; }
  #art.cd.playing #cd { -webkit-animation-play-state: running; animation-play-state: running; }
  /* Cassette: the cover as the label, with reels that turn while playing */
  #cassette { display: none; position: absolute; top: 19%; left: 0; width: 100%; height: 62%;
    border-radius: 4%/6.5%; background: linear-gradient(#2c2c30, #1d1d20);
    box-shadow: 0 2vw 5vw rgba(0,0,0,0.7), 0 0 6vw -1vw var(--accent); }
  #cassette .label { position: absolute; top: 7%; left: 6%; width: 88%; height: 60%; border-radius: 2.5%;
    background: #444 center / cover no-repeat; }
  #cassette .window { position: absolute; top: 38%; left: 24%; width: 52%; height: 22%; border-radius: 1vw;
    background: rgba(10,10,12,0.88); box-shadow: inset 0 0 0 0.25vw rgba(255,255,255,0.08); }
  #cassette .reel { position: absolute; top: 12%; width: 22%; height: 76%; border-radius: 50%;
    background: radial-gradient(circle, #111 22%, transparent 23%),
      repeating-conic-gradient(#e8e8e8 0deg 18deg, #9a9a9a 18deg 60deg);
    -webkit-animation: spin 2.2s linear infinite; animation: spin 2.2s linear infinite;
    -webkit-animation-play-state: paused; animation-play-state: paused; }
  #cassette .reel.left { left: 10%; } #cassette .reel.right { right: 10%; }
  #cassette .screw { position: absolute; width: 2.2%; height: 3.5%; border-radius: 50%; background: #55555a; }
  #cassette .bottom { position: absolute; bottom: 0; left: 18%; width: 64%; height: 20%;
    background: #242428; border-radius: 1vw 1vw 0 0; }
  #art.cassette { background: transparent !important; box-shadow: none; }
  #art.cassette #cassette { display: block; }
  #art.cassette.playing .reel { -webkit-animation-play-state: running; animation-play-state: running; }
  /* Spinning vinyl: the cover becomes the record's centre label */
  #record { display: none; position: absolute; top: 2%; left: 2%; width: 96%; height: 96%; border-radius: 50%;
    background:
      radial-gradient(circle, rgba(0,0,0,0) 34%, rgba(255,255,255,0.05) 34.5%, rgba(0,0,0,0) 35.5%),
      repeating-radial-gradient(circle, #111 0, #111 0.35%, #1c1c1c 0.55%, #111 0.8%),
      #111;
    will-change: transform;
    -webkit-animation: spin 1.8s linear infinite; animation: spin 1.8s linear infinite;
    -webkit-animation-play-state: paused; animation-play-state: paused; }
  #record::after { content: ""; position: absolute; top: 0; left: 0; right: 0; bottom: 0; border-radius: 50%;
    background: conic-gradient(from 20deg, rgba(255,255,255,0) 0deg, rgba(255,255,255,0.08) 30deg,
      rgba(255,255,255,0) 70deg, rgba(255,255,255,0) 180deg, rgba(255,255,255,0.06) 210deg,
      rgba(255,255,255,0) 250deg); }
  #record .label { position: absolute; top: 32%; left: 32%; width: 36%; height: 36%; border-radius: 50%;
    background: #333 center / cover no-repeat; box-shadow: 0 0 0 0.3vw rgba(0,0,0,0.5);
    -webkit-transform: translateZ(0); transform: translateZ(0); }   /* its own layer */
  #record .hole { position: absolute; top: 48.8%; left: 48.8%; width: 2.4%; height: 2.4%; border-radius: 50%;
    background: #0b0b0d; z-index: 2; }
  #art.vinyl { background: transparent !important; box-shadow: none; border-radius: 50%; }
  #art.vinyl #record { display: block; }
  /* The record's shadow stays still behind it, so the spinning part never needs
     redrawing when the accent colour changes with the track */
  #art.vinyl::before { content: ""; position: absolute; top: 2%; left: 2%; width: 96%; height: 96%;
    border-radius: 50%; box-shadow: 0 2vw 5vw rgba(0,0,0,0.7), 0 0 6vw -1vw var(--accent); }
  #art.vinyl.playing #record { -webkit-animation-play-state: running; animation-play-state: running; }
  @-webkit-keyframes spin { from { -webkit-transform: rotate(0deg); } to { -webkit-transform: rotate(360deg); } }
  @keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
  #info { margin-left: 5vw; min-width: 0; transform-origin: left center; transition: transform 0.4s; }
  body.has-upnext #wrap { padding-bottom: 11vh; }
  #title { font-size: 4.2vw; font-weight: 700; line-height: 1.1; margin: 0 0 1vw;
    max-width: 48vw; overflow: hidden; display: -webkit-box;
    -webkit-box-orient: vertical; -webkit-line-clamp: 2; }
  #artist { font-size: 2.6vw; opacity: 0.9; margin: 0 0 0.4vw; }
  #album { font-size: 1.9vw; opacity: 0.6; margin: 0 0 3vw; }
  .row { display: flex; align-items: baseline; font-size: 1.7vw; margin: 0.5vw 0; }
  .label { width: 14vw; opacity: 0.8; flex: none; color: var(--accent); transition: color 1.5s; }
  #progress { display: flex; align-items: center; margin: 0 0 2.2vw; font-size: 1.3vw;
    font-variant-numeric: tabular-nums; }
  #track { position: relative; width: 30vw; height: 0.45vw; border-radius: 1vw;
    background: rgba(255,255,255,0.15); margin: 0 1.2vw; overflow: hidden; }
  #fill { position: absolute; left: 0; top: 0; bottom: 0; width: 0; border-radius: 1vw;
    background: var(--accent); transition: background 1.5s; }
  #elapsed, #remaining { opacity: 0.7; min-width: 5vw; }
  #remaining { text-align: left; }
  #elapsed { text-align: right; }
  #health { position: fixed; top: 3vh; left: 2.5vw; display: flex; align-items: center;
    font-size: 1.1vw; color: #ffc27a; max-width: 40vw; }
  #health .dot { width: 0.7vw; height: 0.7vw; border-radius: 50%; flex: none;
    background: #3fbf6a; opacity: 0.35; transition: background 0.5s, opacity 0.5s; }
  #health.warn .dot { background: #ffb020; opacity: 1; box-shadow: 0 0 0.8vw #ffb020; }
  #health .htext { margin-left: 0.8vw; opacity: 0.9; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  #idleinfo { display: none; margin-left: 5vw; min-width: 0; max-width: 48vw; }
  body.idle #info, body.idle #upnext { display: none; }
  body.idle #idleinfo { display: block; }
  #idleinfo .prompt { font-size: 1.4vw; text-transform: uppercase; letter-spacing: 0.2vw;
    color: var(--accent); font-weight: 600; margin-bottom: 1.5vw; transition: color 1.5s; }
  #idletitle { font-size: 3.8vw; font-weight: 700; line-height: 1.1; margin-bottom: 1vw; }
  #idleartist { font-size: 2.4vw; opacity: 0.9; margin-bottom: 1.6vw; }
  #idledetails, #idleadded { font-size: 1.6vw; opacity: 0.65; margin: 0.4vw 0; }
  #idleplays { font-size: 1.6vw; margin-top: 2vw; color: #ff8a80; }
  #idlecount { font-size: 1.1vw; opacity: 0.4; margin-top: 3vw; }
  #toast { position: fixed; z-index: 20; top: 2.5vh; left: 2.5vw; max-width: 40vw; padding: 0.8vw 1.5vw;
    border-radius: 2vw; background: rgba(20,20,22,0.85); border: 1px solid rgba(213,16,7,0.45);
    font-size: 1.25vw; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    opacity: 0; pointer-events: none; }
  /* The animation fades it in, holds it, then fades it out by itself */
  #toast.show { -webkit-animation: toast 8.5s ease forwards; animation: toast 8.5s ease forwards; }
  /* "Until the next track": fade in, then stay slightly faded */
  #toast.hold { -webkit-animation: toasthold 0.5s ease forwards; animation: toasthold 0.5s ease forwards; }
  @-webkit-keyframes toasthold {
    0% { opacity: 0; -webkit-transform: translateY(-1.5vh); }
    100% { opacity: 0.8; -webkit-transform: none; }
  }
  @keyframes toasthold {
    0% { opacity: 0; transform: translateY(-1.5vh); }
    100% { opacity: 0.8; transform: none; }
  }
  @-webkit-keyframes toast {
    0% { opacity: 0; -webkit-transform: translateY(-1.5vh); }
    5%, 92% { opacity: 1; -webkit-transform: none; }
    100% { opacity: 0; -webkit-transform: translateY(-1.5vh); }
  }
  @keyframes toast {
    0% { opacity: 0; transform: translateY(-1.5vh); }
    5%, 92% { opacity: 1; transform: none; }
    100% { opacity: 0; transform: translateY(-1.5vh); }
  }
  body.toasting #health { opacity: 0; }
  #toast .tick { color: #5cf09a; font-weight: 700; margin-right: 0.6vw; }
  #toast .by { color: #ff8a80; font-weight: 600; }
  /* "Scan to buy" QR code, under the cover; "Up next" moves along to make room */
  #buyqr { display: none; position: fixed; left: 6vw; bottom: 3vh; align-items: center; gap: 1vw; }
  #buyqr .code { width: 9.5vh; height: 9.5vh; background: #fff; border-radius: 0.6vh; padding: 0.4vh; line-height: 0; }
  #buyqr .code svg { width: 100%; height: 100%; }
  #buyqr .cap { font-size: 1.2vw; line-height: 1.35; }
  #buyqr .cap b { color: #ffc27a; font-weight: 600; }
  body.has-qr #buyqr { display: flex; }
  body.has-qr #wrap { padding-bottom: 13vh; }
  body.idle #buyqr { display: none; }
  #upnext { position: fixed; left: 6vw; right: 6vw; bottom: 4.5vh; font-size: 1.4vw;
    white-space: nowrap; opacity: 0.75; display: flex; align-items: baseline; }
  #upnext .ulabel { color: var(--accent); font-weight: 600; margin-right: 1vw; flex: 0 0 auto;
    text-transform: uppercase; letter-spacing: 0.15vw; font-size: 1.1vw; transition: color 1.5s; }
  /* The track list slides sideways when it doesn't fit (a transform, so the
     TV's graphics chip moves it without redrawing - no effect on the spin). */
  #upnext .uview { flex: 1 1 auto; min-width: 0; overflow: hidden; }
  #upnext .uinner { display: inline-block; white-space: nowrap; will-change: transform; }
  #upnext .sep { opacity: 0.4; margin: 0 1vw; }
  body.has-qr #upnext { left: 49vw; }
  #badge { display: inline-block; margin-top: 2.5vw; padding: 0.7vw 1.6vw; border-radius: 3vw;
    font-size: 1.6vw; font-weight: 600; }
  .good { background: rgba(0,200,90,0.2); color: #5cf09a; }
  .bad  { background: rgba(255,90,60,0.2); color: #ff8a70; }
  .unconfirmed { background: rgba(255,176,32,0.18); color: #ffc27a; }
  .idle { background: rgba(255,255,255,0.1); color: #bbb; }
  #led { display: inline-block; width: 1.3vw; height: 1.3vw; border-radius: 50%;
    margin-right: 0.8vw; vertical-align: middle; box-shadow: 0 0 1vw currentColor; }
  #note { font-size: 1.1vw; opacity: 0.4; margin-top: 0.6vw; }
  #vinyl { display: none; margin-top: 1.6vw; font-size: 1.5vw; max-width: 48vw; }
  #vinyl .vlabel { display: inline-block; padding: 0.5vw 1.2vw; border-radius: 3vw; font-weight: 600;
    background: rgba(170,120,255,0.22); color: #cdb2ff; margin-right: 1vw; }
  #vinyl.artist .vlabel { background: rgba(255,255,255,0.1); color: #ccc; }
  #vinyl.notowned .vlabel { background: rgba(255,160,50,0.2); color: #ffc27a; }
  #vinyl .vtext { opacity: 0.85; }
  #lastfm { display: none; margin-top: 1.2vw; font-size: 1.5vw; max-width: 48vw; }
  #lastfm .llabel { display: inline-block; padding: 0.5vw 1.2vw; border-radius: 3vw; font-weight: 600;
    background: rgba(213,16,7,0.25); color: #ff8a80; margin-right: 1vw; }
  #lastfm .ltext { opacity: 0.85; }
  #lhist { display: block; margin-top: 0.7vw; font-size: 1.3vw; opacity: 0.6; }
  #vprice { display: block; margin-top: 0.7vw; font-size: 1.3vw; opacity: 0.6; }
  .ellipsis { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 45vw; }
  #ver { position: fixed; bottom: 0.6vh; right: 1vw; font-size: 1.1vw; color: #fff;
    opacity: 0.45; letter-spacing: 0.03em; pointer-events: none; transition: opacity 2s ease; }
  #ver.flash { opacity: 0.9; transition: opacity 0.3s ease; }
  #artistrow { display: flex; align-items: center; gap: 0.7vw; max-width: 45vw; }
  #artistrow #artist { max-width: 45vw; flex: 0 1 auto; min-width: 0; }
  /* The light outline keeps a black-on-transparent logo visible on the dark page. */
  #logo { display: none; height: 2.3vw; max-height: 2.3vw; width: auto; max-width: 12vw;
    object-fit: contain; flex: 0 0 auto;
    filter: drop-shadow(0 0 0.12vw rgba(255,255,255,0.9)) drop-shadow(0 0 0.35vw rgba(255,255,255,0.4));
    transform: translateY(-0.25vw); }
  /* Logo in place of the artist name: no text, and room for a bigger logo. */
  #artistrow.logoonly #artist { display: none; }
  #artistrow.logoonly #logo { height: 4.6vw; max-height: 4.6vw; max-width: 30vw; transform: none;
    margin: 0.5vw 0 0.6vw; }
  /* HDMI input in place of the cover: the Now Playing webOS app draws the
     picture over this spot, so the cover itself is hidden. */
  body.hdmi #art { background: transparent !important; box-shadow: none !important;
    -webkit-filter: none !important; filter: none !important; }
  body.hdmi #art > * { visibility: hidden !important; }
  /* Lyrics in place of the cover */
  #lyrics { display: none; position: absolute; left: 0; top: 0; right: 0; bottom: 0; z-index: 5; overflow: hidden;
    border-radius: 1.2vw; background: rgba(10, 10, 14, 0.92); border: 1px solid rgba(255, 255, 255, 0.08);
    box-sizing: border-box; cursor: pointer; }
  body.lyrics #lyrics { display: block; }
  body.lyrics.lyrics-hold #lyrics, body.lyrics.lyrics-none #lyrics { display: none; }
  #lyricslist { position: absolute; left: 7%; right: 7%; top: 0; transition: transform 0.45s ease-out;
    -webkit-transition: -webkit-transform 0.45s ease-out; }
  #lyricslist .ly { font-size: 1.9vw; line-height: 1.3; margin: 0.9vw 0; color: #fff; opacity: 0.3;
    transition: opacity 0.3s; }
  #lyricslist .ly.cur { opacity: 1; font-weight: 600; }
  #lyricslist .lymsg { font-size: 1.7vw; line-height: 1.4; color: #ddd; opacity: 0.8; text-align: center; margin-top: 16vw; }
  #lyricslist .lyplain { font-size: 1.5vw; line-height: 1.45; color: #eee; white-space: pre-wrap; padding-top: 3vw; }
  body.hdmi #art::after { display: none !important; }
</style>
</head>
<body>
<div id="bg"></div>
<div id="upnext"></div>
<div id="buyqr"><div class="code" id="buyqrcode"></div><div class="cap"><b>Scan to buy</b><br><span id="buyqrprice"></span></div></div>
<div id="toast"><span class="tick">&#10003;</span><span class="by" id="toastby"></span><span id="toasttrack"></span></div>
<div id="health"><span class="dot"></span><span class="htext" id="htext"></span></div>
<div id="ver">v__VERSION__ &middot; __BUILD__</div>
<div id="wrap">
  <div id="art"><canvas id="artpixel"></canvas><div id="record"><div class="label" id="recordlabel"></div><div class="hole"></div></div><div id="cd"><div class="print" id="cdprint"></div><div class="hub"></div></div><div id="cassette"><div class="label" id="cassettelabel"></div><div class="window"><div class="reel left"></div><div class="reel right"></div></div><div class="bottom"></div><div class="screw" style="top:3%;left:1.5%"></div><div class="screw" style="top:3%;right:1.5%"></div><div class="screw" style="bottom:4%;left:1.5%"></div><div class="screw" style="bottom:4%;right:1.5%"></div></div><div id="lyrics"><div id="lyricslist"></div></div></div>
  <div id="info">
    <div id="title">Loading...</div>
    <div id="artistrow"><div id="artist" class="ellipsis"></div><img id="logo" alt=""></div>
    <div id="album" class="ellipsis"></div>
    <div id="progress"><span id="elapsed">0:00</span><div id="track"><div id="fill"></div></div><span id="remaining"></span></div>
    <div class="row"><span class="label">Source</span><span id="src"></span></div>
    <div class="row"><span class="label">To DAC</span><span id="dac"></span></div>
    <div class="row" id="ledrow"><span class="label">Zen LED</span><span><span id="led"></span><span id="ledname"></span></span></div>
    <div id="note"></div>
    <div id="badge" class="idle"></div>
    <div id="vinyl"><span class="vlabel" id="vlabel"></span><span class="vtext" id="vtext"></span><span id="vprice"></span></div>
    <div id="lastfm"><span class="llabel" id="llabel">Last.fm</span><span class="ltext" id="ltext"></span><span id="lhist"></span></div>
  </div>
  <div id="idleinfo">
    <div class="prompt">Why not put this one on?</div>
    <div id="idletitle"></div>
    <div id="idleartist"></div>
    <div id="idledetails"></div>
    <div id="idleadded"></div>
    <div id="idleplays"></div>
    <div id="idlecount"></div>
  </div>
</div>
<script>
var lastArt = null;
var lastBuyUrl = null;
var liveOn = false;          // the page is connected to /api/events
var serverLive = false;      // the server is connected to Volumio's live updates
var liveTimer = null;
function startLive() {
  if (!window.EventSource) { return; }
  var es = new EventSource('/api/events');
  es.onopen = function () { liveOn = true; };
  es.onmessage = function () {
    // Something changed: update now (a short pause groups a burst of changes)
    clearTimeout(liveTimer);
    liveTimer = setTimeout(function () { clearTimeout(pollTimer); update(); }, 150);
  };
  es.onerror = function () { liveOn = false; };   // the browser reconnects by itself
}
var upNextWidth = -1;        // "Up next" space the slide was worked out for
var upNextAnim = null;
var lastLogo = null;         // band-logo URL as last drawn ('' means none)
var lastUpNext = null;       // "Up next" as last drawn
var lastLayout = null;       // the details as last fitted
var LAYOUT_IDS = ['title', 'artist', 'album', 'src', 'dac', 'ledname', 'note', 'badge',
                  'vtext', 'vprice', 'ltext', 'lhist'];
var lastScrobbleId;          // undefined until the first update
var toastTimer = null;

// ---------- Cover styles ----------
var coverDrawn = '';        // which cover, style and size the canvas currently shows
var spinning = { vinyl: 1, cd: 1, cassette: 1 };
var SPIN_STOP_AFTER = 2000;  // Volumio can report a momentary stop between tracks
var spinStop = null;
function setCoverStyle(style, url, blocks, playing, gap) {
  var art = document.getElementById('art');
  var cls = style === 'normal' ? '' : style;
  if (spinning[style] && playing) {
    clearTimeout(spinStop); spinStop = null;
    cls += ' playing';
  } else if (spinning[style] && art.classList.contains('playing')) {
    cls += ' playing';                        // keep turning for now
    if (!spinStop) {
      spinStop = setTimeout(function () { spinStop = null; art.classList.remove('playing'); }, SPIN_STOP_AFTER);
    }
  } else {
    clearTimeout(spinStop); spinStop = null;
  }
  if (art.className !== cls) { art.className = cls; }
  if (style === 'bw') { ensureGrain(); }
  if ((style === 'pixel' || style === 'duotone' || style === 'halftone') && url) {
    var key = [url, style, blocks, gap, art.clientWidth].join('|');
    if (coverDrawn !== key) { coverDrawn = key; drawCover(url, style, blocks, gap); }
  }
}

// Film grain for the black-and-white style, made once
var grainMade = false;
function ensureGrain() {
  if (grainMade) { return; }
  grainMade = true;
  try {
    var c = document.createElement('canvas');
    c.width = c.height = 160;
    var ctx = c.getContext('2d');
    var img = ctx.createImageData(160, 160);
    for (var i = 0; i < img.data.length; i += 4) {
      var v = Math.random() * 255;
      img.data[i] = img.data[i + 1] = img.data[i + 2] = v;
      img.data[i + 3] = 255;
    }
    ctx.putImageData(img, 0, 0);
    document.getElementById('art').style.setProperty('--grain', 'url(' + c.toDataURL() + ')');
  } catch (e) { /* no grain */ }
}

// Draw pixel art, duotone or halftone at the cover's full on-screen size
function drawCover(url, style, blocks, gap) {
  var img = new Image();
  img.onload = function () {
    try {
      var art = document.getElementById('art');
      var ratio = window.devicePixelRatio || 1;
      var size = Math.min(1600, Math.max(200, Math.round(art.clientWidth * ratio)));
      var c = document.getElementById('artpixel');
      c.width = c.height = size;
      var ctx = c.getContext('2d');
      ctx.clearRect(0, 0, size, size);

      if (style === 'duotone') {
        var small = document.createElement('canvas');
        var n = Math.min(size, 480);
        small.width = small.height = n;
        var sctx = small.getContext('2d');
        sctx.drawImage(img, 0, 0, n, n);
        var data = sctx.getImageData(0, 0, n, n);
        var hsl = coverHsl(img) || [0.6, 0.5, 0.5];
        var dark = hslToRgb(hsl[0], Math.max(hsl[1], 0.5), 0.1);
        var light = hslToRgb(hsl[0], Math.max(hsl[1], 0.55), 0.72);
        for (var i = 0; i < data.data.length; i += 4) {
          var lum = (0.299 * data.data[i] + 0.587 * data.data[i + 1] + 0.114 * data.data[i + 2]) / 255;
          lum = Math.min(1, Math.max(0, (lum - 0.08) * 1.2));      // a little extra contrast
          data.data[i] = dark[0] + (light[0] - dark[0]) * lum;
          data.data[i + 1] = dark[1] + (light[1] - dark[1]) * lum;
          data.data[i + 2] = dark[2] + (light[2] - dark[2]) * lum;
        }
        sctx.putImageData(data, 0, 0);
        ctx.imageSmoothingEnabled = true;
        ctx.drawImage(small, 0, 0, size, size);
        return;
      }

      // Pixel art and halftone: sample one colour per block
      var sample = document.createElement('canvas');
      sample.width = sample.height = blocks;
      var pctx = sample.getContext('2d');
      pctx.imageSmoothingEnabled = true;
      pctx.drawImage(img, 0, 0, blocks, blocks);
      var px = pctx.getImageData(0, 0, blocks, blocks).data;
      var cell = size / blocks;
      for (var y = 0; y < blocks; y++) {
        for (var x = 0; x < blocks; x++) {
          var o = (y * blocks + x) * 4;
          var r = px[o], g = px[o + 1], b = px[o + 2];
          ctx.fillStyle = 'rgb(' + r + ',' + g + ',' + b + ')';
          if (style === 'halftone') {
            var bright = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
            var rad = cell * 0.56 * Math.sqrt(bright);
            if (rad > 0.4) {
              ctx.beginPath();
              ctx.arc((x + 0.5) * cell, (y + 0.5) * cell, rad, 0, Math.PI * 2);
              ctx.fill();
            }
          } else {
            var inset = gap ? Math.max(1, cell * 0.08) : 0;
            var x0 = Math.round(x * cell + inset), y0 = Math.round(y * cell + inset);
            var x1 = Math.round((x + 1) * cell - inset), y1 = Math.round((y + 1) * cell - inset);
            ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
          }
        }
      }
    } catch (e) { /* leave the previous drawing */ }
  };
  img.src = url;
}

function hslToRgb(h, s, l) {
  var q = l < 0.5 ? l * (1 + s) : l + s - l * s, p = 2 * l - q;
  function f(t) {
    if (t < 0) { t += 1; } if (t > 1) { t -= 1; }
    if (t < 1 / 6) { return p + (q - p) * 6 * t; }
    if (t < 1 / 2) { return q; }
    if (t < 2 / 3) { return p + (q - p) * (2 / 3 - t) * 6; }
    return p;
  }
  return [Math.round(f(h + 1 / 3) * 255), Math.round(f(h) * 255), Math.round(f(h - 1 / 3) * 255)];
}
var toastTrack = null;       // for "until the next track": the track it was shown during
function hideToast() {
  var t = document.getElementById('toast');
  t.className = '';
  t.style.webkitAnimationDuration = '';
  t.style.animationDuration = '';
  document.body.classList.remove('toasting');
  toastTrack = null;
}
var DEFAULT_ICON = document.getElementById('favicon').href;
var pollTimer = null;
var refresh = 5;
var PAGE_BUILD = '__BUILD__';   // baked in when this page was served
var reloadPending = false;

// Every deploy changes the server's BUILD_ID (it's a hash of the file itself),
// even if nobody remembered to bump VERSION. If the server reports a different
// build than this page was served with, the browser is running stale JS from
// before a deploy. Reload to pick it up, but wait for a quiet moment (no toast
// currently showing) so it doesn't visually interrupt anything, and give up
// waiting after 30s either way.
function checkVersion(v) {
  if (!v || v === PAGE_BUILD || reloadPending) { return; }
  reloadPending = true;
  var deadline = Date.now() + 30000;
  (function attempt() {
    var toast = document.getElementById('toast');
    var busy = toast && toast.classList.contains('show');
    if (!busy || Date.now() > deadline) {
      try { sessionStorage.setItem('verUpdated', '1'); } catch (e) {}
      // Plain location.reload() can be satisfied from the browser's in-memory
      // page cache on some WebKit builds (including webOS's), which "reloads"
      // visually but serves the exact same content it already had. A new URL
      // with a cache-busting query forces a genuine network fetch.
      location.replace(location.pathname + '?r=' + Date.now());
      return;
    }
    setTimeout(attempt, 1000);
  })();
}
(function () {
  try {
    if (sessionStorage.getItem('verUpdated')) {
      sessionStorage.removeItem('verUpdated');
      var ver = document.getElementById('ver');
      if (ver) {
        ver.classList.add('flash');
        setTimeout(function () { ver.classList.remove('flash'); }, 4000);
      }
    }
  } catch (e) {}
})();

function setText(id, text) {
  var el = document.getElementById(id);
  if (el.textContent !== text) { el.textContent = text; }     // leave unchanged text alone
}

// ---------- Accent colour from the album art ----------
// The cover's main colour as [hue, saturation, lightness], each 0-1
function coverHsl(img) {
      var c = document.createElement('canvas');
      c.width = c.height = 32;
      var ctx = c.getContext('2d');
      ctx.drawImage(img, 0, 0, 32, 32);
      var d = ctx.getImageData(0, 0, 32, 32).data;
      var buckets = {};
      for (var i = 0; i < d.length; i += 4) {
        var r = d[i], g = d[i + 1], b = d[i + 2];
        var max = Math.max(r, g, b), min = Math.min(r, g, b);
        var sat = max === 0 ? 0 : (max - min) / max;
        if (max < 40 || (min > 225)) { continue; }          // skip near-black and near-white
        var key = (r >> 5) + ',' + (g >> 5) + ',' + (b >> 5);
        var w = 0.2 + sat * sat * 3;                          // favour colourful pixels
        if (!buckets[key]) { buckets[key] = { w: 0, r: 0, g: 0, b: 0 }; }
        var k = buckets[key];
        k.w += w; k.r += r * w; k.g += g * w; k.b += b * w;
      }
      var best = null;
      for (var key2 in buckets) {
        if (!best || buckets[key2].w > best.w) { best = buckets[key2]; }
      }
      if (!best) { return null; }
      return rgbToHsl(best.r / best.w, best.g / best.w, best.b / best.w);
}

// Applies newly-loaded art everywhere it's used. img is the preloaded,
// already-decoded Image (or null if there is none, or it failed to load).
function applyArt(artUrl, cssUrl, img) {
  if (!artUrl) {
    document.documentElement.style.setProperty('--accent', '#9fb4ff');
  } else if (img) {
    try {
      var hsl = coverHsl(img);
      if (hsl) {
        // Keep it readable on the dark background
        var l = Math.max(hsl[2], 0.62), sAdj = Math.max(hsl[1], 0.45);
        document.documentElement.style.setProperty('--accent',
          'hsl(' + Math.round(hsl[0] * 360) + ',' + Math.round(sAdj * 100) + '%,' + Math.round(l * 100) + '%)');
      }
    } catch (e) { /* leave the current accent */ }
  }
  // The backdrop is heavily blurred and the record label is only ever seen as
  // a small circular crop, so a downscaled source looks identical but is far
  // cheaper to decode/composite on TV-class GPUs than the full-res cover -
  // and spreading the four writes across a couple of frames (rather than one
  // synchronous burst) keeps any single frame from stealing enough time to
  // make the spinning-vinyl animation visibly stutter.
  var bgUrl = img ? smallImgUrl(img, 48, 0.6) : cssUrl;
  var labelUrl = img ? smallImgUrl(img, 300, 0.82) : cssUrl;
  document.getElementById('bg').style.backgroundImage = bgUrl;
  document.getElementById('favicon').href = artUrl || DEFAULT_ICON;
  requestAnimationFrame(function () {
    document.getElementById('art').style.backgroundImage = cssUrl;
    document.getElementById('recordlabel').style.backgroundImage = labelUrl;
    requestAnimationFrame(function () {
      document.getElementById('cdprint').style.backgroundImage = cssUrl;
      document.getElementById('cassettelabel').style.backgroundImage = cssUrl;
    });
  });
}

function smallImgUrl(img, size, quality) {
  try {
    var c = document.createElement('canvas');
    c.width = c.height = size;
    var ctx = c.getContext('2d');
    ctx.drawImage(img, 0, 0, size, size);
    return 'url("' + c.toDataURL('image/jpeg', quality) + '")';
  } catch (e) {
    return 'url("' + img.src + '")';
  }
}

function rgbToHsl(r, g, b) {
  r /= 255; g /= 255; b /= 255;
  var max = Math.max(r, g, b), min = Math.min(r, g, b), h = 0, s2 = 0, l = (max + min) / 2;
  if (max !== min) {
    var d = max - min;
    s2 = l > 0.5 ? d / (2 - max - min) : d / (max + min);
    if (max === r) { h = (g - b) / d + (g < b ? 6 : 0); }
    else if (max === g) { h = (b - r) / d + 2; }
    else { h = (r - g) / d + 4; }
    h /= 6;
  }
  return [h, s2, l];
}

// ---------- Progress bar ----------
// Keeps its own clock and only re-syncs to Volumio when the track changes,
// playback pauses/resumes, or Volumio's position is clearly different
// (e.g. after skipping within the track). This stops it jumping back when
// Volumio reports a position that hasn't been updated yet.
var pos = { key: '', start: 0, duration: 0, playing: false, pausedAt: 0, lastReported: -1 };

function fmtTime(sec) {
  sec = Math.max(0, Math.floor(sec));
  var m = Math.floor(sec / 60), s2 = sec % 60;
  return m + ':' + (s2 < 10 ? '0' : '') + s2;
}

function elapsedNow() {
  if (!pos.duration) { return 0; }
  var el = pos.playing ? (Date.now() - pos.start) / 1000 : pos.pausedAt;
  return Math.min(Math.max(el, 0), pos.duration);
}

function syncProgress(s) {
  var key = (s.artist || '') + '|' + (s.album || '') + '|' + (s.title || '');
  var playing = s.status === 'play';
  var reported = (s.seek || 0) / 1000;
  var trackChanged = key !== pos.key;
  var stateChanged = playing !== pos.playing;
  // Only trust a new position if Volumio's own figure has actually moved: an
  // unchanged figure just means it hasn't been updated yet (Tidal Connect can
  // repeat a stuck position). The age-corrected figure changes every time, so
  // it's used to set the bar but not to decide whether to.
  var raw = (s.seek_raw === undefined) ? s.seek : s.seek_raw;
  var reportMoved = raw !== pos.lastReported;
  var drift = Math.abs(elapsedNow() - reported);
  pos.lastReported = raw;

  if (trackChanged || stateChanged || (reportMoved && drift > 4)) {
    pos.key = key;
    pos.start = Date.now() - reported * 1000;
    pos.pausedAt = reported;
  }
  pos.duration = s.duration || 0;
  pos.playing = playing;
}

function drawProgress() {
  var prog = document.getElementById('progress');
  if (!pos.duration) { prog.style.visibility = 'hidden'; return; }
  prog.style.visibility = 'visible';
  var el = elapsedNow();
  document.getElementById('fill').style.width = (el / pos.duration * 100) + '%';
  setText('elapsed', fmtTime(el));
  setText('remaining', fmtTime(pos.duration));   // total length, like the Tidal app
}
setInterval(drawProgress, 500);


// Shrink the title until it fits on at most two lines
var lastTitle = null;
function fitTitle() {
  var el = document.getElementById('title');
  var vw = window.innerWidth / 100;
  var size = 4.2;
  el.style.webkitLineClamp = 'unset';
  el.style.fontSize = size + 'vw';
  while (size > 2.4 && el.scrollHeight > size * vw * 1.1 * 2 + 2) {
    size -= 0.2;
    el.style.fontSize = size + 'vw';
  }
  el.style.webkitLineClamp = '2';
}
window.addEventListener('resize', fitTitle);

// Shrink the details column if it would run into the "Up next" strip
// "Up next": when the list is wider than its space, slide it left until the
// end shows, pause, and glide back - only re-worked out when the contents or
// the space change (the QR code narrows it), so a normal update costs nothing.
function upNextScroll() {
  var view = document.querySelector('#upnext .uview');
  var width = view ? view.clientWidth : 0;
  if (width === upNextWidth) { return; }
  upNextWidth = width;
  if (upNextAnim) { upNextAnim.cancel(); upNextAnim = null; }
  if (!view || !view.firstChild || !view.firstChild.animate) { return; }
  var inner = view.firstChild;
  var shift = inner.scrollWidth - width;
  if (shift <= 2) { return; }                      // it fits: stay still
  var speed = Math.max(20, window.innerWidth * 0.018);   // pixels a second
  var move = shift / speed, hold = 4, rest = 3;
  var total = hold + move + rest + move;
  var to = 'translateX(-' + shift + 'px)';
  upNextAnim = inner.animate([
    { transform: 'translateX(0)', offset: 0 },
    { transform: 'translateX(0)', offset: hold / total, easing: 'ease-in-out' },
    { transform: to, offset: (hold + move) / total },
    { transform: to, offset: (hold + move + rest) / total, easing: 'ease-in-out' },
    { transform: 'translateX(0)', offset: 1 }
  ], { duration: total * 1000, iterations: Infinity });
}
window.addEventListener('resize', function () { upNextWidth = -1; upNextScroll(); });

function fitInfo() {
  var wrap = document.getElementById('wrap');
  var info = document.getElementById('info');
  var cs = window.getComputedStyle(wrap);
  var avail = wrap.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom)
              - window.innerHeight * 0.04;          // keep a small gap
  var h = info.offsetHeight;                        // natural height (ignores the scaling)
  var scale = h > avail ? Math.max(0.6, avail / h) : 1;
  info.style.transform = scale < 1 ? 'scale(' + scale.toFixed(3) + ')' : '';
}
window.addEventListener('resize', fitInfo);

function update() {
  fetch('/api/status', { cache: 'no-store' })
    .then(function (r) { return r.json(); })
    .then(function (s) {
      serverLive = !!s.live;
      checkVersion(s.build);
      if (!s.ok) { lastTitle = null; setText('title', s.error || 'Error'); return; }
      refresh = s.refresh || refresh;
      var title = s.title || (s.status === 'play' ? '' : 'Nothing playing');
      if (title !== lastTitle) { lastTitle = title; setText('title', title); fitTitle(); }
      setText('artist', s.artist);
      setText('album', s.album);
      var logo = document.getElementById('logo');
      var logoUrl = (s.logo && s.logo.url) || '';
      var logoOnly = !!(s.logo && s.logo.replace);
      var logoKey = logoUrl + (logoOnly ? '|only' : '');
      var artistRow = document.getElementById('artistrow');
      if (logoKey !== lastLogo) {
        lastLogo = logoKey;
        if (logoUrl) {
          // Decode off-screen first (same trick as the album art) so the
          // decode cost lands before the swap, not during the track-change
          // burst - setting .src directly here is what was stalling the spin.
          // The artist name stays on screen until the logo has actually
          // loaded, and comes back if it fails, so the line is never blank.
          var pendingKey = logoKey, pendingLogo = logoUrl, pendingOnly = logoOnly;
          var preloadLogo = new Image();
          var showLogo = function () {
            if (pendingKey !== lastLogo) { return; }
            requestAnimationFrame(function () {
              logo.src = pendingLogo;
              logo.style.display = 'inline-block';
              artistRow.classList.toggle('logoonly', pendingOnly);
              fitInfo();
            });
          };
          preloadLogo.onload = function () {
            if (preloadLogo.decode) { preloadLogo.decode().then(showLogo, showLogo); } else { showLogo(); }
          };
          preloadLogo.onerror = function () {
            if (pendingKey !== lastLogo) { return; }
            logo.style.display = 'none';
            artistRow.classList.remove('logoonly');
            fitInfo();
          };
          preloadLogo.src = logoUrl;
        } else {
          logo.removeAttribute('src');
          logo.style.display = 'none';
          artistRow.classList.remove('logoonly');
        }
      }
      setText('src', s.source && s.source.label ? s.source.label : '-');

      var led = document.getElementById('led');
      if (s.dac) {
        setText('dac', s.dac.label);
        led.style.background = s.dac.led.hex;
        led.style.color = s.dac.led.hex;
        setText('ledname', s.dac.led.name + ' (' + s.dac.led.desc + ')');
      } else {
        setText('dac', 'Idle');
        led.style.background = '#444';
        led.style.color = 'transparent';
        setText('ledname', '-');
      }

      // LED row and firmware note: only for iFi DACs
      var fw = s.firmware;
      document.getElementById('ledrow').style.display = fw ? 'flex' : 'none';
      var note = document.getElementById('note');
      if (!fw) {
        note.style.display = 'none';
      } else {
        note.style.display = 'block';
        if (fw.upsamples) {
          note.textContent = "Firmware " + fw.version + " ('c', GTO filter) upsamples, so the real LED shows white.";
        } else if (fw.variant === 'b') {
          note.textContent = "Firmware " + fw.version + " ('b') \u2014 the LED should match.";
        } else {
          note.textContent = "Firmware " + fw.version + " \u2014 the LED should match.";
        }
      }

      // Status dot: faint green when all is well, amber with a short note on a problem
      var hb = document.getElementById('health');
      if (s.health && !s.health.ok) {
        hb.className = 'warn';
        setText('htext', s.health.problems.join(' \u00b7 '));
      } else {
        hb.className = '';
        setText('htext', '');
      }

      // Scrobble confirmation: show each new one once, never ones from before the page loaded
      var ev = s.scrobble_event;
      if (lastScrobbleId === undefined) {
        lastScrobbleId = ev ? ev.id : null;
      } else if (ev && ev.id !== lastScrobbleId) {
        lastScrobbleId = ev.id;
        var opts = s.toast || { seconds: 8, until_next: false };
        if (opts.until_next || opts.seconds > 0) {
          setText('toastby', ev.by ? 'Scrobbled by ' + ev.by : 'Scrobbled to Last.fm');
          setText('toasttrack', ': ' + ev.title);
          var t = document.getElementById('toast');
          t.className = '';
          void t.offsetWidth;                  // restart the animation
          clearTimeout(toastTimer);
          document.body.classList.add('toasting');
          if (opts.until_next) {
            // Stay up until the track playing now changes
            toastTrack = (s.artist || '') + '|' + (s.title || '');
            t.className = 'hold';
          } else {
            var secs = opts.seconds + 0.5;       // plus the fade in and out
            t.style.webkitAnimationDuration = secs + 's';
            t.style.animationDuration = secs + 's';
            t.className = 'show';
            toastTrack = null;
            toastTimer = setTimeout(hideToast, secs * 1000 + 100);
          }
        }
      }
      if (toastTrack !== null && toastTrack !== (s.artist || '') + '|' + (s.title || '')) {
        hideToast();
      }

      var badge = document.getElementById('badge');
      if (s.bitperfect === true) { badge.className = 'good'; badge.textContent = 'Bit-perfect'; }
      else if (s.bitperfect === false) { badge.className = 'bad'; badge.textContent = 'Being resampled'; }
      else if (s.bitperfect === 'pcm') { badge.className = 'idle'; badge.textContent = 'DSD sent as PCM'; }
      else if (s.bitperfect === 'unconfirmed') { badge.className = 'unconfirmed'; badge.textContent = 'Source unconfirmed'; }
      else { badge.className = 'idle'; badge.textContent = s.dac ? 'Checking...' : 'Not playing'; }

      var vinyl = document.getElementById('vinyl');
      if (s.vinyl && s.vinyl.level && s.vinyl.level !== 'none') {
        vinyl.style.display = 'block';
        vinyl.className = s.vinyl.level;
        setText('vlabel', s.vinyl.label);
        setText('vtext', s.vinyl.text);
        setText('vprice', s.vinyl.price || '');
      } else {
        vinyl.style.display = 'none';
      }

      var lf = document.getElementById('lastfm');
      if (s.lastfm && s.lastfm.text) {
        lf.style.display = 'block';
        setText('llabel', (s.history_source || 'Last.fm') + (s.lastfm.loved ? ' \u2665' : ''));
        setText('ltext', s.lastfm.text);
        setText('lhist', s.lastfm.history || '');
      } else {
        lf.style.display = 'none';
      }

      syncProgress(s);
      drawProgress();
      lyricsStatus(s);

      // "Scan to buy" QR code (only when switched on in settings)
      var buy = s.buy;
      if (buy && buy.svg) {
        if (buy.url !== lastBuyUrl) {
          lastBuyUrl = buy.url;
          document.getElementById('buyqrcode').innerHTML = buy.svg;
        }
        setText('buyqrprice', 'from ' + buy.price);
        document.body.classList.add('has-qr');
      } else {
        document.body.classList.remove('has-qr');
      }

      var un = document.getElementById('upnext');
      var unKey = JSON.stringify(s.upnext || null) + '|' + (s.service || '');
      if (unKey !== lastUpNext) {                    // only rebuild "Up next" when it changes
      lastUpNext = unKey;
      un.innerHTML = '';
      if (s.upnext) {
        var lab = document.createElement('span');
        lab.className = 'ulabel';
        lab.textContent = 'Up next';
        var svc = String(s.service || '').toLowerCase();
        var connectName = svc.indexOf('connect') >= 0
          ? (svc.indexOf('tidal') >= 0 ? 'Tidal Connect'
             : svc.indexOf('spotify') >= 0 ? 'Spotify Connect' : 'Connect')
          : '';
        if (s.upnext.shuffle) {
          // With a "Connect" service the shuffle belongs to its app, and there's no
          // "up next" to show, so name the app instead
          if (connectName) { lab.textContent = connectName; }
          un.appendChild(lab);
          un.appendChild(document.createTextNode('Shuffle is on'));
        } else if (s.upnext.tracks && s.upnext.tracks.length) {
          un.appendChild(lab);
          var view = document.createElement('span');
          view.className = 'uview';
          var inner = document.createElement('span');
          inner.className = 'uinner';
          for (var i = 0; i < s.upnext.tracks.length; i++) {
            if (i > 0) {
              var sep = document.createElement('span');
              sep.className = 'sep';
              sep.textContent = '\u00b7';
              inner.appendChild(sep);
            }
            var t = s.upnext.tracks[i];
            inner.appendChild(document.createTextNode(t.title + (t.artist ? ' \u2014 ' + t.artist : '')));
          }
          view.appendChild(inner);
          un.appendChild(view);
        } else if (connectName) {
          // A Connect session with no shuffle flag and no queue to show -
          // still worth naming, so the strip doesn't just disappear.
          lab.textContent = connectName;
          un.appendChild(lab);
          un.appendChild(document.createTextNode('Playing via ' + connectName));
        }
      }
      // Make room for the strip only when it's showing
      if (un.childNodes.length) { document.body.classList.add('has-upnext'); }
      else { document.body.classList.remove('has-upnext'); }
      upNextWidth = -1;                              // new contents: work out the slide again
      }
      upNextScroll();

      // Idle screen: suggest a record when nothing has played for a while,
      // or (once a day) something scrobbled on this date in a past year
      var idle = s.idle && s.idle.active;
      var onThisDay = idle && s.idle.kind === 'onthisday';
      if (idle && onThisDay) {
        document.body.classList.add('idle');
        document.querySelector('#idleinfo .prompt').textContent =
          s.idle.years_ago === 1 ? '1 year ago today' : s.idle.years_ago + ' years ago today';
        setText('idletitle', s.idle.title);
        setText('idleartist', s.idle.artist);
        setText('idledetails', s.idle.album || '');
        setText('idleadded', '');
        setText('idleplays', '');
        setText('idlecount', 'From your ' + (s.history_source || 'Last.fm') + ' scrobbles in ' + s.idle.year);
      } else if (idle) {
        document.body.classList.add('idle');
        document.querySelector('#idleinfo .prompt').textContent = 'Why not put this one on?';
        setText('idletitle', s.idle.title);
        setText('idleartist', s.idle.artist);
        setText('idledetails', s.idle.details);
        setText('idleadded', s.idle.added ? 'In your collection since ' + s.idle.added : '');
        setText('idleplays', s.idle.plays || '');
        setText('idlecount', 'Picked at random from ' + s.idle.count + ' records \u00b7 a new one every 10 minutes');
      } else {
        document.body.classList.remove('idle');
      }
      var artUrl = idle ? (s.idle.cover || '') : s.albumart;

      // Cover style: normal, pixel art or spinning vinyl
      var cov = s.cover || { style: 'normal', pixel_blocks: 32, vinyl_when_owned: true, pixel_gap: false };
      var owned = idle || (s.vinyl && s.vinyl.level === 'album');
      var style = (cov.vinyl_when_owned && owned) ? 'vinyl' : cov.style;
      setCoverStyle(style, artUrl, cov.pixel_blocks, s.status === 'play' && !idle, cov.pixel_gap);

      if (artUrl !== lastArt) {
        lastArt = artUrl;
        if (!artUrl) {
          applyArt(artUrl, 'none', null);
        } else {
          // Preload off-screen and wait for a full decode before swapping it
          // in, so the browser never paints a half-downloaded image.
          var pending = artUrl;
          var preload = new Image();
          var ready = function () {
            if (pending === lastArt) { applyArt(pending, 'url("' + pending + '")', preload); }
          };
          preload.onload = function () {
            if (preload.decode) { preload.decode().then(ready, ready); } else { ready(); }
          };
          preload.onerror = function () {
            if (pending === lastArt) { applyArt(pending, 'url("' + pending + '")', null); }
          };
          preload.src = artUrl;
        }
      }

      // Fit the details above "Up next", but only when something that affects
      // the layout has changed (not on every progress-bar tick)
      var layout = LAYOUT_IDS.map(function (id) { return document.getElementById(id).textContent; }).join('|')
                   + '|' + document.body.className + '|' + document.getElementById('vinyl').style.display
                   + '|' + document.getElementById('lastfm').style.display + '|' + (lastBuyUrl || '')
                   + '|' + lastLogo;
      if (layout !== lastLayout) { lastLayout = layout; fitInfo(); }

      // Tab title: track and artist
      var tabTitle = onThisDay ? 'On this day \u2014 ' + s.idle.title
                   : idle ? 'Pick a record \u2014 ' + s.idle.title
                   : (s.title ? s.title + (s.artist ? ' \u2014 ' + s.artist : '') : 'Now playing');
      if (document.title !== tabTitle) { document.title = tabTitle; }
    })
    .catch(function () { lastTitle = null; liveOn = false; setText('title', 'Connection lost - retrying...'); })
    .then(function () {
      clearTimeout(pollTimer);
      // With live updates, changes arrive at once, so a slower backstop check is enough
      pollTimer = setTimeout(update, (liveOn && serverLive ? 10 : refresh) * 1000);
    });
}

// ---------- Keep the TV awake ----------
// Uses the Wake Lock API where the browser allows it; otherwise plays a tiny,
// silent, looping video, which stops most TV browsers dimming or sleeping.
var KEEPAWAKE_VIDEO = 'data:video/mp4;base64,AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAAMrbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAAB9AAAQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAAlV0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAAB9AAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAABAAAAAQAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAAfQAAAAAAABAAAAAAHNbWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAABAAAAAgABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAABeG1pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAAThzdGJsAAAAuHN0c2QAAAAAAAAAAQAAAKhhdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAABAAEABIAAAASAAAAAAAAAABFUxhdmM2MC4zMS4xMDIgbGlieDI2NAAAAAAAAAAAAAAAGP//AAAALmF2Y0MBQsAK/+EAFmdCwArZHsBEAAADAAQAAAMACDxImSABAAVoy4PLIAAAABBwYXNwAAAAAQAAAAEAAAAUYnRydAAAAAAAAApAAAAKQAAAABhzdHRzAAAAAAAAAAEAAAACAABAAAAAABRzdHNzAAAAAAAAAAEAAAABAAAAHHN0c2MAAAAAAAAAAQAAAAEAAAACAAAAAQAAABxzdHN6AAAAAAAAAAAAAAACAAAChgAAAAoAAAAUc3RjbwAAAAAAAAABAAADWwAAAGJ1ZHRhAAAAWm1ldGEAAAAAAAAAIWhkbHIAAAAAAAAAAG1kaXJhcHBsAAAAAAAAAAAAAAAALWlsc3QAAAAlqXRvbwAAAB1kYXRhAAAAAQAAAABMYXZmNjAuMTYuMTAwAAAACGZyZWUAAAKYbWRhdAAAAnAGBf//bNxF6b3m2Ui3lizYINkj7u94MjY0IC0gY29yZSAxNjQgcjMxMDggMzFlMTlmOSAtIEguMjY0L01QRUctNCBBVkMgY29kZWMgLSBDb3B5bGVmdCAyMDAzLTIwMjMgLSBodHRwOi8vd3d3LnZpZGVvbGFuLm9yZy94MjY0Lmh0bWwgLSBvcHRpb25zOiBjYWJhYz0wIHJlZj0zIGRlYmxvY2s9MTowOjAgYW5hbHlzZT0weDE6MHgxMTEgbWU9aGV4IHN1Ym1lPTcgcHN5PTEgcHN5X3JkPTEuMDA6MC4wMCBtaXhlZF9yZWY9MSBtZV9yYW5nZT0xNiBjaHJvbWFfbWU9MSB0cmVsbGlzPTEgOHg4ZGN0PTAgY3FtPTAgZGVhZHpvbmU9MjEsMTEgZmFzdF9wc2tpcD0xIGNocm9tYV9xcF9vZmZzZXQ9LTIgdGhyZWFkcz0xIGxvb2thaGVhZF90aHJlYWRzPTEgc2xpY2VkX3RocmVhZHM9MCBucj0wIGRlY2ltYXRlPTEgaW50ZXJsYWNlZD0wIGJsdXJheV9jb21wYXQ9MCBjb25zdHJhaW5lZF9pbnRyYT0wIGJmcmFtZXM9MCB3ZWlnaHRwPTAga2V5aW50PTI1MCBrZXlpbnRfbWluPTEgc2NlbmVjdXQ9NDAgaW50cmFfcmVmcmVzaD0wIHJjX2xvb2thaGVhZD00MCByYz1jcmYgbWJ0cmVlPTEgY3JmPTIzLjAgcWNvbXA9MC42MCBxcG1pbj0wIHFwbWF4PTY5IHFwc3RlcD00IGlwX3JhdGlvPTEuNDAgYXE9MToxLjAwAIAAAAAOZYiEBb///w9FAAFPf4AAAAAGQZo4CvqA';
var wakeLock = null;

function startVideoKeepAwake() {
  var v = document.getElementById('keepawake');
  if (!v) {
    v = document.createElement('video');
    v.id = 'keepawake';
    v.muted = true;
    v.loop = true;
    v.setAttribute('muted', '');
    v.setAttribute('playsinline', '');
    v.src = KEEPAWAKE_VIDEO;
    document.body.appendChild(v);
  }
  var p = v.play();
  if (p && p.catch) { p.catch(function () {}); }
}

function keepAwake() {
  if ('wakeLock' in navigator && window.isSecureContext) {
    navigator.wakeLock.request('screen')
      .then(function (lock) { wakeLock = lock; })
      .catch(startVideoKeepAwake);
  } else {
    startVideoKeepAwake();
  }
}
keepAwake();
document.addEventListener('visibilitychange', function () {
  if (document.visibilityState === 'visible') { keepAwake(); }
});
// Some browsers only allow playback after a button press on the remote
document.addEventListener('keydown', keepAwake);
document.addEventListener('click', keepAwake);
// Check every 30 seconds that the video is still playing
setInterval(function () {
  var v = document.getElementById('keepawake');
  if (v && v.paused) { startVideoKeepAwake(); }
}, 30000);

// ---------- Protect the screen from burn-in ----------
// Drift the whole layout by a few pixels every minute.
setInterval(function () {
  var dx = Math.round(Math.random() * 24 - 12);
  var dy = Math.round(Math.random() * 24 - 12);
  document.getElementById('wrap').style.transform = 'translate(' + dx + 'px,' + dy + 'px)';
}, 60000);

// ---------- Reload every 6 hours ----------
// Keeps long-running TV browsers fresh. Only reloads if the server is up.
setInterval(function () {
  fetch('/api/status', { cache: 'no-store' })
    .then(function (r) { if (r.ok) { location.reload(); } })
    .catch(function () {});
}, 6 * 60 * 60 * 1000);

// ---------- Lyrics ----------
// Yellow on the remote (or L, or a click on the cover) shows the lyrics in place
// of the cover. Lines with times follow the track; plain lyrics drift down it.
var LY = { enabled: false, offset: 0, on: false, key: null, lines: null, plain: false, cur: -1, tries: 0, timer: null };
try { LY.on = localStorage.getItem('np.lyrics') === '1'; } catch (e) {}
if (LY.on) { document.body.classList.add('lyrics'); }
var lastS = null;

function lyricIndex(lines, t) {
  var lo = 0, hi = lines.length - 1, ans = -1;
  while (lo <= hi) {
    var mid = (lo + hi) >> 1;
    if (lines[mid][0] <= t) { ans = mid; lo = mid + 1; } else { hi = mid - 1; }
  }
  return ans;
}

function lyricsMessage(text) {
  var list = document.getElementById('lyricslist');
  list.innerHTML = '';
  list.style.transform = '';
  var d = document.createElement('div');
  d.className = 'lymsg';
  d.textContent = text;
  list.appendChild(d);
  LY.lines = null; LY.plain = false;
}

// The panel can be switched on but standing aside: with no lyrics for a track
// the cover (and any HDMI picture) comes back until a track that has some
function lyricsHidden() { return document.body.classList.contains('lyrics-none'); }

function lyricsShow(shown) {
  var visible = LY.on && shown && !document.body.classList.contains('lyrics-hold');
  if (shown) { document.body.classList.remove('lyrics-none'); } else { document.body.classList.add('lyrics-none'); }
  if (visible) { document.body.classList.remove('hdmi'); }
  try { window.parent.postMessage({ type: 'np-lyrics', on: visible }, '*'); } catch (e) {}
}

// Say why there are no lyrics, then give the cover back
function lyricsNone(text) {
  lyricsShow(true);
  lyricsMessage(text);
  clearTimeout(LY.timer);
  LY.timer = setTimeout(function () { lyricsShow(false); }, 4000);
}

function lyricsKey(s) { return (s.artist || '') + '|' + (s.album || '') + '|' + (s.title || ''); }

function lyricsLoad(s) {
  clearTimeout(LY.timer);
  var key = lyricsKey(s);
  LY.key = key; LY.cur = -1; LY.tries = 0;
  if (!LY.enabled) { lyricsNone('Lyrics are switched off. Turn them on in the settings.'); return; }
  if (!s.title || !s.artist) { lyricsNone('Nothing playing'); return; }
  // After a track with none, search behind the cover rather than flashing the panel
  lyricsShow(!lyricsHidden());
  lyricsMessage('Looking for lyrics\u2026');
  var url = '/api/lyrics?artist=' + encodeURIComponent(s.artist) + '&title=' + encodeURIComponent(s.title)
    + '&album=' + encodeURIComponent(s.album || '') + '&duration=' + encodeURIComponent(s.duration || 0);
  (function ask() {
    fetch(url, { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (LY.key !== key || !LY.on) { return; }
        if (d.status === 'loading' && LY.tries++ < 20) { LY.timer = setTimeout(ask, 1500); return; }
        var list = document.getElementById('lyricslist');
        if (d.status === 'ok' && d.synced && d.synced.length) {
          lyricsShow(true);
          list.innerHTML = '';
          for (var i = 0; i < d.synced.length; i++) {
            var line = document.createElement('div');
            line.className = 'ly';
            line.textContent = d.synced[i][1] || '\u266a';
            list.appendChild(line);
          }
          LY.lines = d.synced; LY.plain = false; LY.cur = -2;
          lyricsTick();
        } else if (d.status === 'ok' && d.plain) {
          lyricsShow(true);
          list.innerHTML = '';
          var p = document.createElement('div');
          p.className = 'lyplain';
          p.textContent = d.plain;
          list.appendChild(p);
          LY.lines = null; LY.plain = true;
          lyricsTick();
        } else {
          lyricsNone(d.instrumental ? 'Instrumental' : d.status === 'error' ? "Couldn't reach the lyrics service"
            : d.status === 'loading' ? 'Lyrics are taking too long' : d.status === 'off' ? 'Lyrics are switched off. Turn them on in the settings.' : 'No lyrics for this track');
        }
      })
      .catch(function () { if (LY.key === key && LY.on) { lyricsNone("Couldn't load the lyrics"); } });
  })();
}

function lyricsTick() {
  if (!LY.on) { return; }
  var box = document.getElementById('lyrics'), list = document.getElementById('lyricslist');
  var el = elapsedNow() + LY.offset;
  if (LY.plain) {
    var extra = Math.max(0, list.scrollHeight - box.clientHeight * 0.85);
    var f = pos.duration ? Math.min(1, Math.max(0, el / pos.duration)) : 0;
    list.style.transform = 'translateY(' + (-f * extra) + 'px)';
    return;
  }
  if (!LY.lines) { return; }
  var i = lyricIndex(LY.lines, el);
  if (i === LY.cur) { return; }
  var kids = list.children;
  if (LY.cur >= 0 && kids[LY.cur]) { kids[LY.cur].className = 'ly'; }
  LY.cur = i;
  if (i >= 0 && kids[i]) {
    kids[i].className = 'ly cur';
    list.style.transform = 'translateY(' + (box.clientHeight / 2 - (kids[i].offsetTop + kids[i].offsetHeight / 2)) + 'px)';
  } else {
    list.style.transform = 'translateY(' + (box.clientHeight * 0.45) + 'px)';
  }
}
setInterval(lyricsTick, 250);

function setLyrics(on) {
  LY.on = on;
  try { localStorage.setItem('np.lyrics', on ? '1' : '0'); } catch (e) {}
  clearTimeout(LY.timer);
  if (on) { document.body.classList.add('lyrics'); }
  else { document.body.classList.remove('lyrics'); }
  lyricsShow(true);
  if (on) { if (lastS) { lyricsLoad(lastS); } else { lyricsMessage('Looking for lyrics\u2026'); } }
}

// Yellow, L or a click. While standing aside, the first press says why again
function toggleLyrics() {
  if (LY.on && lyricsHidden()) {
    lyricsShow(true);
    if (lastS) { lyricsLoad(lastS); }
  } else { setLyrics(!LY.on); }
}

function lyricsStatus(s) {
  lastS = s;
  var wasEnabled = LY.enabled, wasHeld = document.body.classList.contains('lyrics-hold');
  LY.enabled = !!(s.lyrics && s.lyrics.enabled);
  LY.offset = (s.lyrics && s.lyrics.offset) || 0;
  if (s.idle && s.idle.active) { document.body.classList.add('lyrics-hold'); }
  else { document.body.classList.remove('lyrics-hold'); }
  if (LY.on && wasHeld !== document.body.classList.contains('lyrics-hold')) { lyricsShow(!lyricsHidden()); }
  // 6: also reload when lyrics are allowed or disallowed part way through a track
  if (LY.on && (lyricsKey(s) !== LY.key || wasEnabled !== LY.enabled)) { lyricsLoad(s); }
}

document.addEventListener('keydown', function (e) {
  if (e.ctrlKey || e.altKey || e.metaKey) { return; }
  if (e.keyCode === 405 || e.keyCode === 76) { toggleLyrics(); }
});
document.getElementById('art').addEventListener('click', toggleLyrics);

// ---------- HDMI input in place of the cover ----------
// Only inside the Now Playing webOS app, which shows the page in a frame.
// The page tells the app where the cover is, and the app draws the TV's
// HDMI input there (the page itself can't open the TV's inputs).
(function () {
  if (window.parent === window) { return; }
  var last = '';
  function sendArt(force) {
    var a = document.getElementById('art');
    if (!a) { return; }
    var r = a.getBoundingClientRect();
    var shown = r.width > 0 && r.height > 0 && getComputedStyle(a).display !== 'none';
    var key = [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height), shown].join(',');
    if (key === last && !force) { return; }
    last = key;
    window.parent.postMessage({ type: 'np-art', x: r.left, y: r.top, w: r.width, h: r.height, shown: shown }, '*');
  }
  // Often enough to follow the burn-in drift, and cheap when nothing moves
  setInterval(sendArt, 250);
  window.addEventListener('resize', function () { sendArt(true); });
  window.addEventListener('message', function (e) {
    var d = e.data || {};
    if (d.type === 'np-toggle-lyrics') {
      toggleLyrics();
    } else if (d.type === 'np-hdmi') {
      if (d.on && (!LY.on || lyricsHidden() || document.body.classList.contains('lyrics-hold'))) { document.body.classList.add('hdmi'); } else { document.body.classList.remove('hdmi'); }
    } else if (d.type === 'np-hello') {
      sendArt(true);
    }
  });
  // Red switches between the HDMI input and the cover, OK makes the picture
  // full screen and Back returns. Pass them on in case the remote's keys come
  // to the page rather than the app; the app decides what each one does.
  document.addEventListener('keydown', function (e) {
    var k = e.keyCode;
    if (k === 403 || k === 461) {
      window.parent.postMessage({ type: 'np-key', key: k }, '*');
    } else if (k === 13 && document.body.classList.contains('hdmi')) {
      window.parent.postMessage({ type: 'np-key', key: k }, '*');
    }
  });
  sendArt(true);
})();

update();
startLive();
</script>
</body>
</html>
"""


# ---------------- Last.fm scrobbling ----------------
# Scrobbles what Volumio plays, except "Connect" services such as Tidal Connect
# and Spotify Connect, whose own apps already scrobble.

LASTFM_API = "https://ws.audioscrobbler.com/2.0/"


def lastfm_signed(method, params, http_post=True, api_key=None, secret=None):
    """Call a signed Last.fm method (needs the API key and shared secret)."""
    api_key = api_key or LASTFM_KEY
    secret = secret or LASTFM_SECRET
    p = dict(params)
    p.update({"method": method, "api_key": api_key})
    sig_src = "".join(k + str(p[k]) for k in sorted(p)) + secret
    p["api_sig"] = hashlib.md5(sig_src.encode("utf-8")).hexdigest()
    p["format"] = "json"
    data = urllib.parse.urlencode(p).encode("utf-8")
    req = urllib.request.Request(LASTFM_API, data=data if http_post else None,
                                 headers={"User-Agent": "VolumioNowPlaying/1.0"})
    if not http_post:
        req = urllib.request.Request(LASTFM_API + "?" + data.decode(),
                                     headers={"User-Agent": "VolumioNowPlaying/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            result = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            result = json.loads(e.read().decode("utf-8"))
        except Exception:
            raise IOError("Last.fm HTTP %s" % e.code)
    if "error" in result:
        raise IOError("Last.fm error %s: %s" % (result.get("error"), result.get("message")))
    return result


class Scrobbler:
    POLL = 5

    def __init__(self):
        self.lock = threading.Lock()
        self.enabled = bool(DATA_SOURCE == "lastfm" and LASTFM_ON and LASTFM_SCROBBLE and LASTFM_SESSION)
        self.creds = {"api_key": LASTFM_SESSION_DATA.get("api_key"),
                      "secret": LASTFM_SESSION_DATA.get("secret")}
        self.error_at = 0
        self.status = ("Off" if (not LASTFM_ON or DATA_SOURCE != "lastfm") else "Not connected" if not LASTFM_SESSION
                       else ("On" if self.enabled else "Off"))
        self.error = ""
        self.last_scrobble = ""
        self.last_service = ""
        self.skipping = False
        self.pending = []           # scrobbles waiting to be sent (e.g. while offline)
        self.track = None           # the play currently being timed
        if self.enabled:
            threading.Thread(target=self._loop, daemon=True).start()

    @staticmethod
    def skip_service(service):
        return "connect" in (service or "").lower()

    def _loop(self):
        last_tick = time.time()
        while True:
            time.sleep(self.POLL)
            now = time.time()
            elapsed = min(now - last_tick, self.POLL * 3)
            last_tick = now
            try:
                state = VOLUMIO.get()
            except Exception:
                continue
            try:
                self._tick(state, now, elapsed)
            except Exception as e:
                self.error = str(e)
            self._flush()

    def _tick(self, state, now, elapsed):
        service = state.get("service") or ""
        self.last_service = service
        artist, title = state.get("artist") or "", state.get("title") or ""
        if not artist or not title:
            return
        duration = state.get("duration") or 0
        seek = (state.get("seek") or 0) / 1000.0
        key = (artist, title, state.get("album") or "", duration)

        t = self.track
        restarted = t and t["key"] == key and seek + 10 < t["last_seek"]
        if not t or t["key"] != key or restarted:
            self.skipping = self.skip_service(service)
            self.track = t = {"key": key, "artist": artist, "title": title,
                              "album": state.get("album") or "", "duration": duration,
                              "start": int(now - seek), "played": 0.0, "last_seek": seek,
                              "done": False}
            if not self.skipping and state.get("status") == "play":
                self._now_playing(t)
        t["last_seek"] = seek
        if self.skipping or t["done"] or state.get("status") != "play":
            return
        t["played"] += elapsed
        # Last.fm's rule: tracks over 30 seconds, once half or 4 minutes has played
        if duration and duration <= 30:
            return
        needed = min(duration / 2.0, 240) if duration else 240
        if t["played"] >= needed:
            t["done"] = True
            with self.lock:
                self.pending.append(dict(t))

    def _now_playing(self, t):
        try:
            params = {"artist": t["artist"], "track": t["title"], "sk": LASTFM_SESSION}
            if t["album"]:
                params["album"] = t["album"]
            if t["duration"]:
                params["duration"] = int(t["duration"])
            lastfm_signed("track.updateNowPlaying", params, **self.creds)
        except Exception as e:
            self.error = "Now playing: %s" % e
            self.error_at = time.time()

    def _flush(self):
        with self.lock:
            batch = self.pending[:50]
        if not batch:
            return
        params = {"sk": LASTFM_SESSION}
        for i, t in enumerate(batch):
            params["artist[%d]" % i] = t["artist"]
            params["track[%d]" % i] = t["title"]
            params["timestamp[%d]" % i] = t["start"]
            if t["album"]:
                params["album[%d]" % i] = t["album"]
            if t["duration"]:
                params["duration[%d]" % i] = int(t["duration"])
        try:
            lastfm_signed("track.scrobble", params, **self.creds)
        except Exception as e:
            self.error = "Scrobble: %s" % e
            self.error_at = time.time()
            print("Last.fm scrobble error: %s" % e, flush=True)
            return
        with self.lock:
            self.pending = self.pending[len(batch):]
        last = batch[-1]
        self.last_scrobble = "%s \u2014 %s (%s)" % (last["artist"], last["title"],
                                                   time.strftime("%H:%M", time.localtime()))
        self.error = ""
        self.error_at = 0
        print("Last.fm: scrobbled %d track(s)" % len(batch), flush=True)

    def debug(self):
        return {
            "enabled": self.enabled,
            "status": self.status,
            "connected_as": LASTFM_SESSION_DATA.get("user", ""),
            "current_service": self.last_service,
            "skipping_current": self.skipping,
            "waiting_to_send": len(self.pending),
            "last_scrobble": self.last_scrobble,
            "error": self.error,
        }


# ---------------- Scrobble confirmations ----------------
# Watches your Last.fm recent tracks, so the page can confirm a scrobble
# whichever app sent it (the Tidal app for Tidal Connect, or this page for
# Volumio's own playback), and warn when tracks stop reaching Last.fm.

class ScrobbleWatch:
    TICK = 5                 # seconds between checks of what Volumio is playing
    POLL = 30                # seconds between checks of Last.fm
    WAIT = 5 * 60            # how long after a track ends to wait for its scrobble
    MISSES_TO_WARN = 3       # missed scrobbles in a row before the status dot warns

    def __init__(self):
        self.lock = threading.Lock()
        self.user = (LASTFM_USER or LASTFM_SESSION_DATA.get("user", "")) if LASTFM_ON else ""
        self.key = (LASTFM_KEY or LASTFM_SESSION_DATA.get("api_key", "")) if LASTFM_ON else ""
        self.current = None      # the play in progress
        self.pending = []        # finished plays still waiting for their scrobble
        self.seen = set()        # scrobbles already matched, so none counts twice
        self.event_id = 0
        self.last_event = None   # latest confirmation, for the page's message
        self.misses = 0
        self.miss_service = ""
        self.error = ""
        self.enabled = bool(KOITO_URL) if DATA_SOURCE == "koito" else bool(self.user and self.key)
        if self.enabled:
            threading.Thread(target=self._loop, daemon=True).start()

    # --- who is expected to scrobble a play ---
    @staticmethod
    def scrobbled_by(service):
        svc = (service or "").lower()
        if DATA_SOURCE == "koito":
            return "Koito"                  # your own scrobbler sends every play, Connect services included
        if "connect" in svc:
            if "tidal" in svc:
                return "Tidal"
            if "spotify" in svc:
                return "Spotify"
            return "the app"
        if SCROBBLER.enabled:
            return "Volumio"
        return ""

    @staticmethod
    def qualifies(play):
        d = play["duration"]
        if d and d <= 30:
            return False
        return play["played"] >= (min(d / 2.0, 240) if d else 240)

    def _loop(self):
        last_tick = time.time()
        last_poll = 0
        while True:
            time.sleep(self.TICK)
            now = time.time()
            elapsed = min(now - last_tick, self.TICK * 3)
            last_tick = now
            try:
                self._follow(VOLUMIO.get(), now, elapsed)
            except Exception:
                pass
            active = (self.current and self.current["playing"]) or self.pending
            if active and now - last_poll >= self.POLL:
                last_poll = now
                try:
                    self._check(self._recent(), now)
                    self.error = ""
                except Exception as e:
                    self.error = str(e)
            self._expire(now)

    def _follow(self, state, now, elapsed):
        artist, title = state.get("artist") or "", state.get("title") or ""
        playing = state.get("status") == "play"
        if not artist or not title:
            if self.current:
                self.current["playing"] = False
            return
        seek = (state.get("seek") or 0) / 1000.0
        key = (artist, title, state.get("album") or "", state.get("duration") or 0)
        c = self.current
        restarted = c and c["key"] == key and seek + 10 < c["last_seek"]
        if not c or c["key"] != key or restarted:
            self._finish(now)
            c = self.current = {"key": key, "artist": artist, "title": title,
                                "service": state.get("service") or "",
                                "duration": state.get("duration") or 0,
                                "start": now - seek, "played": 0.0, "last_seek": seek,
                                "confirmed": False, "playing": playing}
        c["last_seek"] = seek
        c["playing"] = playing
        if playing:
            c["played"] += elapsed

    def _finish(self, now):
        """The current play has ended: expect its scrobble if it should have one."""
        c = self.current
        self.current = None
        if c and not c["confirmed"] and self.qualifies(c) and self.scrobbled_by(c["service"]):
            c["deadline"] = now + self.WAIT
            with self.lock:
                self.pending.append(c)

    def _recent(self):
        if DATA_SOURCE == "koito":
            return KOITO.recent()
        params = {"method": "user.getRecentTracks", "user": self.user, "api_key": self.key,
                  "limit": 20, "format": "json"}
        data = lastfm_get("https://ws.audioscrobbler.com/2.0/?" + urllib.parse.urlencode(params))
        items = (data.get("recenttracks") or {}).get("track") or []
        if isinstance(items, dict):
            items = [items]
        out = []
        for it in items:
            if (it.get("@attr") or {}).get("nowplaying"):
                continue                       # "now playing", not a scrobble yet
            uts = int((it.get("date") or {}).get("uts") or 0)
            if uts:
                out.append({"uts": uts, "title": it.get("name") or "",
                            "artist": (it.get("artist") or {}).get("#text") or ""})
        return out

    @staticmethod
    def matches(scrobble, play):
        if norm(scrobble["title"]) != norm(play["title"]):
            return False
        a, b = norm(scrobble["artist"]), norm(play["artist"])
        return contains_words(a, b) or contains_words(b, a)

    def _check(self, recent, now):
        with self.lock:
            plays = list(self.pending) + ([self.current] if self.current else [])
        for sc in sorted(recent, key=lambda x: x["uts"]):
            ident = (sc["uts"], norm(sc["title"]))
            if ident in self.seen:
                continue
            for play in plays:
                if play["confirmed"] or sc["uts"] < play["start"] - 120 or not self.matches(sc, play):
                    continue
                play["confirmed"] = True
                self.seen.add(ident)
                self.misses = 0
                le = self.last_event
                repeat = le and norm(le["title"]) == norm(play["title"]) and \
                    norm(le["artist"]) == norm(play["artist"]) and now - le["at"] < 600
                if not repeat:
                    self.event_id += 1
                    announce_change()
                    self.last_event = {"id": self.event_id, "title": play["title"], "artist": play["artist"],
                                       "by": self.scrobbled_by(play["service"]), "at": now}
                break
        with self.lock:
            self.pending = [p for p in self.pending if not p["confirmed"]]
        if len(self.seen) > 500:
            self.seen = set(list(self.seen)[-200:])

    def _expire(self, now):
        with self.lock:
            expired = [p for p in self.pending if now > p["deadline"]]
            self.pending = [p for p in self.pending if now <= p["deadline"]]
        for p in expired:
            self.misses += 1
            self.miss_service = p["service"]

    def problem(self):
        if self.misses < self.MISSES_TO_WARN:
            return ""
        svc = (self.miss_service or "").lower()
        name = LASTFM.source_name
        if "connect" in svc and "tidal" in svc:
            return "Scrobbling: Tidal Connect tracks aren't reaching %s" % name
        return "Scrobbling: the last %d tracks didn't reach %s" % (self.misses, name)

    def debug(self):
        return {"enabled": self.enabled, "waiting_for": len(self.pending),
                "consecutive_misses": self.misses, "last_confirmed": self.last_event,
                "error": self.error}


def lastfm_auth_url(host):
    cb = "http://%s/lastfm/callback" % host
    return "https://www.last.fm/api/auth/?" + urllib.parse.urlencode({"api_key": LASTFM_KEY, "cb": cb})


def lastfm_finish_auth(token):
    """Swap the one-time token from Last.fm for a permanent session key."""
    result = lastfm_signed("auth.getSession", {"token": token}, http_post=False)
    session = result.get("session", {})
    if not session.get("key"):
        raise IOError("Last.fm did not return a session")
    save_lastfm_session({"session_key": session["key"], "user": session.get("name", ""),
                         "api_key": LASTFM_KEY, "secret": LASTFM_SECRET})
    return session.get("name", "")


# ---------------- Update notice ----------------
# Checks GitHub's changelog now and then, and tells the settings page when a
# newer version is available. Nothing is downloaded or installed automatically.

UPDATE_EVERY = 6 * 3600


def version_tuple(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (0,)


def parse_changelog(text):
    """Return (newest version, up to three short notes about it) from CHANGELOG.md."""
    m = re.search(r"^## (\d+\.\d+\.\d+)", text, re.M)
    if not m:
        return None, []
    section = text[m.end():]
    nxt = re.search(r"^## ", section, re.M)
    if nxt:
        section = section[:nxt.start()]
    notes = []
    for line in section.splitlines():
        if line.startswith("- "):
            note = re.sub(r"\*\*|`", "", line[2:]).strip()
            note = re.split(r"(?<=[.:])\s", note)[0].rstrip(":,")     # first sentence is plenty
            if len(note) > 110:
                note = note[:110].rsplit(" ", 1)[0].rstrip(",;:") + "\u2026"
            notes.append(note)
        if len(notes) == 3:
            break
    return m.group(1), notes


class UpdateCheck:
    def __init__(self):
        self.enabled = bool(CONFIG.get("update_check", True))
        self.latest = ""
        self.notes = []
        self.checked = ""
        self.error = ""

    def check(self):
        try:
            req = urllib.request.Request(UPDATE_URL, headers={"User-Agent": "VolumioNowPlaying/%s" % VERSION})
            with urllib.request.urlopen(req, timeout=10) as r:
                latest, notes = parse_changelog(r.read().decode("utf-8", "replace"))
            if not latest:
                raise IOError("couldn't read the changelog")
            self.latest, self.notes, self.error = latest, notes, ""
        except Exception as e:
            self.error = str(e)
        self.checked = time.strftime("%d %b %H:%M")

    def available(self):
        return bool(self.latest) and version_tuple(self.latest) > version_tuple(VERSION)

    def start(self):
        if not self.enabled:
            return

        def loop():
            time.sleep(60)                  # let everything else start first
            while True:
                self.check()
                time.sleep(UPDATE_EVERY)
        threading.Thread(target=loop, daemon=True).start()


UPDATES = UpdateCheck()


# ---------------- Settings page ----------------

CONFIG_FILE = os.path.join(HERE, "config.json")
CURRENCIES = ["GBP", "USD", "EUR", "JPY", "AUD", "CAD"]


def load_config():
    try:
        with open(CONFIG_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def restart_soon():
    """Restart this program so new settings take effect."""
    def go():
        time.sleep(1)
        os.execv(sys.executable, [sys.executable] + sys.argv)
    threading.Thread(target=go, daemon=True).start()


# ---------------- Backup and restore ----------------

SECRET_KEYS = ("discogs_token", "lastfm_api_key", "lastfm_secret", "fanart_api_key")
MAX_BACKUP_BYTES = 200 * 1024


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def make_backup(include_keys):
    """Everything needed to restore the page's settings, as a dict."""
    cfg = load_config()
    if not include_keys:
        cfg = {k: v for k, v in cfg.items() if k not in SECRET_KEYS}
    cfg.pop("lastfm_session_key", None)       # old-style copies; the session file is used instead
    cfg.pop("lastfm_session_user", None)
    backup = {"nowplaying_backup": 1, "version": VERSION,
              "created": time.strftime("%Y-%m-%d %H:%M"), "includes_keys": bool(include_keys),
              "config": cfg}
    if include_keys:
        session = _read_json(LASTFM_SESSION_FILE)
        tv_key = _read_json(TV_KEY_FILE)
        if session:
            backup["lastfm_session"] = session
        if tv_key:
            backup["lgtv_key"] = tv_key
    return backup


def restore_backup(raw):
    """Restore settings from a backup file's contents. Returns a short summary."""
    if len(raw) > MAX_BACKUP_BYTES:
        raise ValueError("That file is too large to be a settings backup.")
    try:
        data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except ValueError:
        raise ValueError("That file isn't a settings backup (it isn't valid JSON).")
    if not isinstance(data, dict) or data.get("nowplaying_backup") != 1 or not isinstance(data.get("config"), dict):
        raise ValueError("That file isn't a settings backup from this page.")

    current = load_config()
    cfg = dict(data["config"])
    # A backup made without keys keeps the keys that are already saved here
    for k in SECRET_KEYS:
        if k not in cfg and current.get(k):
            cfg[k] = current[k]
    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONFIG_FILE)

    restored = ["settings"]
    session = data.get("lastfm_session")
    if isinstance(session, dict) and session.get("session_key"):
        save_lastfm_session(session)
        restored.append("Last.fm connection")
    tv_key = data.get("lgtv_key")
    if isinstance(tv_key, dict) and tv_key.get("client_key"):
        with open(TV_KEY_FILE, "w") as f:
            json.dump({"client_key": tv_key["client_key"]}, f)
        restored.append("TV pairing")
    restart_soon()
    return "Restored " + ", ".join(restored) + " from a backup made " + str(data.get("created", "earlier")) + "."


def save_settings(form):
    def val(name):
        return (form.get(name) or [""])[0].strip()

    cfg = load_config()
    cfg["discogs_user"] = val("discogs_user")
    cfg["lastfm_user"] = val("lastfm_user")
    for secret in ("discogs_token", "lastfm_api_key", "lastfm_secret", "fanart_api_key"):
        if val(secret + "_clear"):
            cfg[secret] = ""
        elif val(secret):
            cfg[secret] = val(secret)           # blank = keep the saved value
        else:
            cfg.setdefault(secret, "")
    cur = val("currency").upper()
    cfg["currency"] = cur if cur in CURRENCIES else "GBP"
    try:
        cfg["refresh_seconds"] = max(2, min(60, int(val("refresh_seconds"))))
    except ValueError:
        cfg["refresh_seconds"] = 5
    cfg["tv_keepalive"] = bool(val("tv_keepalive"))
    cfg["tv_keepalive_only_when_playing"] = bool(val("tv_keepalive_only_when_playing"))
    cfg["tv_keepalive_input"] = val("tv_keepalive_input") or "move"
    try:
        cfg["tv_screen_off_minutes"] = max(0, min(240, int(val("tv_screen_off_minutes"))))
    except ValueError:
        cfg["tv_screen_off_minutes"] = 15
    if val("tv_ip"):
        cfg["tv_ip"] = val("tv_ip")
    else:
        cfg.pop("tv_ip", None)
    cfg["tv_auto_launch"] = bool(val("tv_auto_launch"))
    try:
        cfg["tv_auto_launch_gap"] = max(0, min(3600, int(val("tv_auto_launch_gap"))))
    except (TypeError, ValueError):
        cfg["tv_auto_launch_gap"] = 120
    if val("tv_mac"):
        cfg["tv_mac"] = val("tv_mac")
    else:
        cfg.pop("tv_mac", None)
    message, message_ok = "", True
    if val("tv_lookup_mac"):
        try:
            with TV.lock:
                ip = TV.ip
            found_ip = None
            if not ip:
                ip = found_ip = discover_tv_ip()
                if not ip:
                    raise IOError("couldn't find the TV on the network (is it turned on?)")
                with TV.lock:
                    TV.ip = ip
                cfg["tv_ip"] = ip
            # The ARP cache is the reliable path - it doesn't depend on the TV's
            # webOS version supporting any particular remote-control API. Only
            # fall back to asking the TV directly if that's somehow empty.
            mac = arp_lookup(ip) or TV.get_mac()
            cfg["tv_mac"] = mac
            message = "Found the TV's MAC address: %s" % mac
            if found_ip:
                message += " (and its IP: %s)" % found_ip
        except Exception as e:
            message, message_ok = "Couldn't look up the TV's MAC address: %s" % e, False
            print("TV MAC lookup failed: %s" % e, flush=True)
    cfg["lastfm_scrobble"] = bool(val("lastfm_scrobble"))
    cfg["lyrics_enabled"] = bool(val("lyrics_enabled"))
    try:
        cfg["lyrics_offset"] = max(-10.0, min(10.0, float(val("lyrics_offset") or 0)))
    except ValueError:
        cfg["lyrics_offset"] = 0.0
    cfg["data_source"] = val("data_source") if val("data_source") in ("koito", "lastfm") else "koito"
    koito = val("koito_url").rstrip("/")
    if koito and not re.match(r"^https?://", koito, re.I):
        koito = "https://" + koito
    cfg["koito_url"] = koito
    cfg["lastfm_enabled"] = bool(val("lastfm_enabled"))
    cfg["update_check"] = bool(val("update_check"))
    try:
        cfg["toast_seconds"] = max(0, min(60, int(val("toast_seconds"))))
    except ValueError:
        cfg["toast_seconds"] = 8
    cfg["toast_until_next"] = bool(val("toast_until_next"))
    style = val("cover_style")
    cfg["cover_style"] = style if style in COVER_STYLES else "normal"
    try:
        cfg["pixel_blocks"] = max(8, min(96, int(val("pixel_blocks"))))
    except ValueError:
        cfg["pixel_blocks"] = 32
    cfg["vinyl_when_owned"] = bool(val("vinyl_when_owned"))
    cfg["buy_qr"] = bool(val("buy_qr"))
    cfg["zen_led_scheme"] = val("zen_led_scheme") if val("zen_led_scheme") in LED_SCHEMES else "older"
    cfg["pixel_gap"] = bool(val("pixel_gap"))
    if os.path.exists(LASTFM_SESSION_FILE):
        cfg.pop("lastfm_session_key", None)
        cfg.pop("lastfm_session_user", None)
    if val("lastfm_disconnect"):
        cfg.pop("lastfm_session_key", None)
        cfg.pop("lastfm_session_user", None)
        try:
            os.remove(LASTFM_SESSION_FILE)
        except OSError:
            pass
    if val("tv_repair"):
        try:
            os.remove(TV_KEY_FILE)
        except OSError:
            pass
    if val("clear_logo_cache"):
        try:
            os.remove(BAND_LOGOS.cache_file)
        except OSError:
            pass
    cfg["logo_skip_artists"] = val("logo_skip_artists")
    cfg["band_logos"] = bool(val("band_logos"))
    cfg["logo_mode"] = val("logo_mode") if val("logo_mode") in ("beside", "instead") else "beside"
    cfg["logo_keep_name_artists"] = val("logo_keep_name_artists")

    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONFIG_FILE)
    restart_soon()
    return message, message_ok


def settings_page(saved=False, message="", message_ok=True):
    cfg = load_config()
    e = lambda v: html.escape(str(v if v is not None else ""), quote=True)

    def secret_field(name, label, help_text):
        is_set = bool(cfg.get(name)) and not str(cfg.get(name)).startswith("PASTE")
        state = "Saved \u2014 leave blank to keep it" if is_set else "Not set"
        return (
            '<label>%s<input type="password" name="%s" autocomplete="off" placeholder="%s"></label>'
            '<div class="help">%s%s</div>'
            % (label, name, e(state), help_text,
               ' <label class="inline"><input type="checkbox" name="%s_clear"> Remove saved value</label>' % name
               if is_set else ""))

    def checked(name, default=True):
        return " checked" if cfg.get(name, default) else ""

    options = "".join('<option%s>%s</option>' % (" selected" if c == cfg.get("currency", "GBP") else "", c)
                      for c in CURRENCIES)
    inputs = ["move", "BLUE", "RED", "GREEN", "YELLOW"]
    tv_inputs = "".join('<option value="%s"%s>%s</option>' % (
        i, " selected" if i == cfg.get("tv_keepalive_input", "move") else "",
        "Pointer nudge (move)" if i == "move" else i + " button") for i in inputs)

    sc = SCROBBLER.debug()
    has_secret = all(cfg.get(k) and not str(cfg.get(k)).startswith("PASTE")
                     for k in ("lastfm_secret", "lastfm_api_key"))
    session_now = load_lastfm_session()
    if session_now.get("session_key"):
        connect = ('<div class="help">Scrobbling as <b>%s</b>.'
                   ' <label class="inline"><input type="checkbox" name="lastfm_disconnect"> Disconnect</label></div>'
                   % e(session_now.get("user", "")))
    elif has_secret:
        connect = ('<a class="btn" href="/lastfm/connect">Connect to Last.fm</a>'
                   '<div class="help">You\'ll approve it on Last.fm\'s website, then come back here.</div>')
    else:
        connect = '<div class="help">Save your API key and shared secret first, then connect.</div>'
    scrobble_html = (
        secret_field("lastfm_secret", "Shared secret",
                     "Needed for scrobbling. It's on the same Last.fm page as your API key.")
        + '<label class="check"><input type="checkbox" name="lastfm_scrobble"%s> Scrobble what Volumio plays</label>'
          '<div class="help">Tidal Connect and other \u201cConnect\u201d services are skipped, because their own apps scrobble them.</div>'
          % checked("lastfm_scrobble")
        + connect
        + '<label>Show scrobble message for (seconds)'
          '<input type="number" name="toast_seconds" min="0" max="60" value="%s"></label>'
          '<div class="help">From 1 to 60 seconds. Enter 0 to turn the message off.</div>'
          % e(cfg.get("toast_seconds", 8))
        + '<label class="check"><input type="checkbox" name="toast_until_next"%s> Keep it until the next track starts</label>'
          '<div class="help">When ticked, the number above is ignored and the message stays up, slightly faded, until the track changes.</div>'
          % checked("toast_until_next", False))

    ds_opts = "".join('<option value="%s"%s>%s</option>' % (v, " selected" if v == DATA_SOURCE else "", t)
                      for v, t in (("koito", "Koito (your own scrobble server)"), ("lastfm", "Last.fm")))
    datasource_html = (
        '<h2>Data source</h2>'
        '<label>Play counts, history, "On this day" and scrobble checks come from<select name="data_source">%s</select></label>'
        '<label>Koito address<input type="text" name="koito_url" value="%s" '
        'placeholder="https://music.example.com" autocomplete="off"></label>'
        '<div class="help">Koito only needs to be reachable: the page reads your public listening history, so there is no key. '
        'With Koito, your own scrobbler sends the plays, so this page\'s Last.fm scrobbling stays off. '
        'The Last.fm section below is only used when Last.fm is chosen here.</div>'
        % (ds_opts, e(KOITO_URL)))
    datasource_html += (
        '<h2>Lyrics</h2>'
        '<label class="check"><input type="checkbox" name="lyrics_enabled"%s> Allow lyrics</label>'
        '<div class="help">Press <b>Yellow</b> on the remote (or <b>L</b> on a keyboard, or click the cover) to show the '
        'lyrics in place of the cover, and again to bring the cover back. They come from LRCLIB, a free lyrics '
        'database, so only tracks it knows have them. Not every track has lyrics with times; some only have the plain words.</div>'
        '<label>Timing (seconds)<input type="number" name="lyrics_offset" min="-10" max="10" step="0.1" value="%s"></label>'
        '<div class="help">If lines come up late, enter a positive number such as 0.5 to show each line earlier. '
        'A negative number shows them later.</div>'
        % (checked("lyrics_enabled", False), e(("%g" % LYRICS_OFFSET))))

    labels = {"normal": "Normal", "pixel": "Pixel art", "duotone": "Duotone", "bw": "Black and white",
              "halftone": "Halftone", "vinyl": "Spinning vinyl", "cd": "CD", "cassette": "Cassette"}
    style_opts = "".join('<option value="%s"%s>%s</option>' % (
        k, " selected" if k == cfg.get("cover_style", "normal") else "", labels[k]) for k in COVER_STYLES)
    if not UPDATES.enabled:
        update_line = "Update check is off."
    elif UPDATES.error:
        update_line = "Couldn't check for updates (%s)." % e(UPDATES.error)
    elif UPDATES.checked:
        update_line = ("Version %s is available." % e(UPDATES.latest)) if UPDATES.available() \
            else "You're up to date (last checked %s)." % e(UPDATES.checked)
    else:
        update_line = "Not checked yet."
    update_html = ('<label class="check"><input type="checkbox" name="update_check"%s> Check GitHub for new versions</label>'
                   '<div class="help">%s <a href="/settings/check-update" style="color:#9fb4ff">Check now</a>. '
                   'Nothing is installed automatically.</div>' % (checked("update_check", True), update_line))
    led_now = cfg.get("zen_led_scheme", "older")
    led_html = ('<label>Zen LED colours<select name="zen_led_scheme">'
                '<option value="older"%s>Older manual: yellow 44.1/48 kHz, white above, cyan DSD, red DSD256</option>'
                '<option value="newer"%s>Newer manual: green up to 96 kHz, yellow above, cyan DSD, blue DSD256</option>'
                '</select></label><div class="help">For the &ldquo;Zen LED should be&rdquo; line, if you have an iFi Zen DAC. '
                'iFi\u2019s manuals disagree; play a CD-quality track and match what your LED shows.</div>'
                % (" selected" if led_now == "older" else "", " selected" if led_now == "newer" else ""))
    cover_html = (
        '<label>Cover style<select name="cover_style">%s</select></label>' % style_opts
        + '<label>Pixel and dot size (blocks across)<input type="number" name="pixel_blocks" min="8" max="96" value="%s"></label>'
          '<div class="help">For pixel art and halftone: from 8 (very blocky) to 96 (fine). The default is 32.</div>'
          % e(cfg.get("pixel_blocks", 32))
        + '<label class="check"><input type="checkbox" name="pixel_gap"%s> Gaps between pixels (mosaic look)</label>'
          % checked("pixel_gap", False)
        + '<label class="check"><input type="checkbox" name="vinyl_when_owned"%s> Switch to spinning vinyl when I own it on vinyl</label>'
          '<div class="help">Uses your Discogs collection. The record spins while music plays and stops when paused.</div>'
          % checked("vinyl_when_owned", True)
        + update_html + led_html)

    restart_html = """
<h2>Volumio</h2>
<p class="sub" style="margin-bottom:10px">If Volumio seems stuck, for example the wrong track keeps showing, a restart usually fixes it.</p>
<button type="button" id="restartbtn" style="margin-top:0;background:#8a2a1c">Restart Volumio</button>
<div class="help" id="restartmsg">This restarts the whole Volumio PC, so the music stops and everything comes back in a minute or two.</div>
<script>
document.getElementById('restartbtn').onclick = function () {
  var msg = document.getElementById('restartmsg');
  if (!confirm('Restart Volumio now? The music will stop while it restarts.')) { return; }
  fetch('/settings/restart-volumio', { method: 'POST' })
    .then(function (res) { return res.json(); })
    .then(function (j) { msg.textContent = j.message; })
    .catch(function () { msg.textContent = 'Could not reach the page.'; });
};
</script>"""
    backup_html = """
<h2>Backup</h2>
<p class="sub" style="margin-bottom:10px">Save your settings to a file, so you can restore them quickly after a Volumio update or reinstall.</p>
<a class="btn" style="background:#4a6cf7" href="/settings/backup?keys=1">Download settings with keys</a>
<a class="btn" style="background:#333;margin-left:8px" href="/settings/backup?keys=0">Download without keys</a>
<div class="help">"With keys" includes your Discogs token, Last.fm key and secret, Last.fm connection and TV pairing, so a restore
needs nothing re-entered. Keep that file private. "Without keys" is safe to share.</div>
<label>Restore from a backup file<input type="file" id="restorefile" accept=".json,application/json"></label>
<button type="button" id="restorebtn" style="margin-top:12px;background:#333">Restore</button>
<div class="help" id="restoremsg">Restoring replaces your current settings, then the page restarts.</div>
<script>
document.getElementById('restorebtn').onclick = function () {
  var f = document.getElementById('restorefile').files[0];
  var msg = document.getElementById('restoremsg');
  if (!f) { msg.textContent = 'Choose a backup file first.'; return; }
  var r = new FileReader();
  r.onload = function () {
    fetch('/settings/restore', { method: 'POST', body: r.result })
      .then(function (res) { return res.json(); })
      .then(function (j) {
        msg.textContent = j.message;
        if (j.ok) { setTimeout(function () { location.href = '/settings'; }, 5000); }
      })
      .catch(function () { msg.textContent = 'Could not reach the page to restore.'; });
  };
  r.readAsText(f);
};
</script>"""

    diag_links = [
        ("/api/tv", "LG TV", "pairing, screen state and the last auto-launch attempt"),
        ("/api/discogs", "Discogs", "records loaded, last sync and anything not counted as vinyl"),
        ("/api/logos", "Band logos", "which logo each artist is using and the last Wikidata lookup"),
        ("/api/scrobble", "Scrobbling", "what the Last.fm scrobbler is doing"),
        ("/api/live", "Live connection", "the link to Volumio that announces changes"),
        ("/api/status", "Now playing data", "the raw data the TV page draws from"),
    ]
    diagnostics_html = (
        '<h2>Diagnostics</h2>'
        '<p class="sub" style="margin-bottom:10px">Plain data pages for troubleshooting. '
        'None of them show your keys or tokens.</p>'
        + "".join('<div style="margin:6px 0"><a href="%s" target="_blank" style="color:#9fb4ff">%s</a>'
                  '<span class="help"> \u2013 %s</span></div>' % (href, e(name), e(desc))
                  for href, name, desc in diag_links))

    d, t, fw, bl = DISCOGS.debug(), TV.debug(), dac_firmware(), BAND_LOGOS.debug()
    status = [
        ("Discogs", ("%d records loaded" % d["releases_loaded"]) if d["user"] else "Not set up",
         d.get("error")),
        (LASTFM.source_name,
         "Off" if (DATA_SOURCE == "lastfm" and not LASTFM_ON) else "Connected" if LASTFM.ready else "Not set up",
         LASTFM.error),
        ("LG TV", ("%s%s" % (t["status"], " (paired)" if t["paired"] else "")) if t["enabled"] else "Off",
         t.get("error")),
        ("Scrobbling",
         "Sent by your Koito scrobbler, not this page" if DATA_SOURCE == "koito" else
         ("Off" if not sc["enabled"] else
          ("On" + ((" \u00b7 last: " + sc["last_scrobble"]) if sc["last_scrobble"] else "")
           + (" \u00b7 skipping %s" % sc["current_service"] if sc["skipping_current"] else "")))
         if session_now.get("session_key") else "Not connected",
         sc.get("error")),
        ("Live updates", ("On (%s)" % LIVE.protocol) if LIVE.connected else "Off, checking every few seconds",
         "" if LIVE.connected else LIVE.error),
        ("DAC firmware", ("%s %s" % (fw["product"], fw["version"])) if fw else "No iFi DAC detected", ""),
        ("Band logos", "Off" if not bl["switched_on"] else
         ("%d cached, %d with a logo" % (bl["cached_artists"], bl["with_logo"]))
         if bl["enabled"] else "Not set up", bl.get("error") if bl["switched_on"] else ""),
    ]
    rows = "".join('<tr><th>%s</th><td>%s%s</td></tr>' % (
        e(a), e(b), ('<div class="err">%s</div>' % e(c)) if c else "") for a, b, c in status)

    banner = '<div class="saved">Saved. Restarting with the new settings\u2026</div>' if saved else ""
    if message:
        banner += '<div class="%s">%s</div>' % ("saved" if message_ok else "warn-msg", e(message))
    # The auto-refresh picks up the restart, but a result worth reading (the MAC
    # lookup, say) needs long enough on screen to actually read it first.
    if saved:
        banner += '<meta http-equiv="refresh" content="%d;url=/settings">' % (5 if not message else 30)
    if UPDATES.available():
        notes = "".join("<li>%s</li>" % e(x) for x in UPDATES.notes)
        banner += ('<div class="update"><b>Version %s is available</b> (you have %s).'
                   '%s<div style="margin-top:8px">To update, log in to Volumio over SSH and run:</div>'
                   '<code>%s</code><div style="margin-top:6px"><a href="%s" target="_blank">See everything that\u2019s new</a>'
                   '</div></div>' % (e(UPDATES.latest), e(VERSION),
                                     ("<ul>%s</ul>" % notes) if notes else "", e(INSTALL_COMMAND), e(CHANGELOG_URL)))

    return """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Now-playing settings</title>
<style>
  body { margin: 0; background: #0f1012; color: #eee; font-family: "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
  main { max-width: 640px; margin: 0 auto; padding: 32px 20px 60px; }
  h1 { font-size: 26px; margin: 0 0 6px; } h2 { font-size: 18px; margin: 32px 0 12px; color: #9fb4ff; }
  p.sub { color: #999; margin: 0 0 24px; }
  label { display: block; margin: 14px 0 4px; font-weight: 600; }
  label.inline { display: inline; font-weight: 400; margin: 0 0 0 8px; }
  input[type=text], input[type=password], input[type=number], select {
    width: 100%%; box-sizing: border-box; margin-top: 6px; padding: 10px 12px; border-radius: 8px;
    border: 1px solid #333; background: #1b1c20; color: #eee; font-size: 15px; font-weight: 400; }
  .check { display: flex; align-items: center; gap: 10px; margin: 14px 0 4px; font-weight: 600; }
  .help { color: #888; font-size: 13px; margin-top: 4px; }
  .help a { color: #9fb4ff; }
  a.btn { display: inline-block; margin-top: 14px; padding: 10px 20px; border-radius: 8px;
    background: #d51007; color: #fff; font-weight: 600; text-decoration: none; }
  button { margin-top: 28px; padding: 12px 28px; border: 0; border-radius: 8px; background: #4a6cf7;
    color: #fff; font-size: 16px; font-weight: 600; cursor: pointer; }
  table { width: 100%%; border-collapse: collapse; } th, td { text-align: left; padding: 8px 0; border-bottom: 1px solid #222; vertical-align: top; }
  th { width: 38%%; color: #aaa; font-weight: 400; }
  .err { color: #ff8a70; font-size: 13px; margin-top: 2px; }
  .update { background: rgba(74,108,247,0.15); color: #cdd6ff; padding: 14px 16px; border-radius: 8px;
    margin-bottom: 20px; line-height: 1.4; }
  .update ul { margin: 8px 0 0; padding-left: 20px; }
  .update code { display: block; margin-top: 6px; padding: 8px 10px; background: #0b0b0d; border-radius: 6px;
    color: #eee; font-size: 12px; word-break: break-all; }
  .update a { color: #9fb4ff; }
  .saved { background: rgba(0,200,90,0.15); color: #5cf09a; padding: 12px 16px; border-radius: 8px; margin-bottom: 20px; }
  .warn-msg { background: rgba(255,80,60,0.15); color: #ff8a80; padding: 12px 16px; border-radius: 8px; margin-bottom: 20px; }
  .foot { color: #666; font-size: 12px; margin-top: 40px; }
</style></head>
<body><main>
%s
<h1>Now-playing settings</h1>
<p class="sub">Changes take effect a few seconds after saving. <a href="/" style="color:#9fb4ff">Open the page</a></p>

<h2>Status</h2>
<table>%s</table>

<form method="post" action="/settings">
%s
<h2>Discogs</h2>
<label>Username<input type="text" name="discogs_user" value="%s" autocomplete="off"></label>
%s
<label>Currency for prices<select name="currency">%s</select></label>
<label class="check"><input type="checkbox" name="buy_qr"%s> Show a QR code to buy records I don't own</label>
<div class="help">Off by default. When on, records you don't own show a code under the cover that opens the cheapest Discogs listings on your phone.</div>

<h2>Last.fm (used only if chosen above)</h2>
<label class="check"><input type="checkbox" name="lastfm_enabled"%s> Use Last.fm</label>
<div class="help">Untick to stop play counts, "On this day" and scrobbling. Your username, keys and connection stay saved, so ticking it again brings everything back.</div>
<label>Username<input type="text" name="lastfm_user" value="%s" autocomplete="off"></label>
%s
%s

<h2>LG TV keep-alive</h2>
<label class="check"><input type="checkbox" name="tv_keepalive"%s> Stop the LG screen-saver while the page is open</label>
<label class="check"><input type="checkbox" name="tv_keepalive_only_when_playing"%s> Only while music is playing</label>
<label>What to send the TV<select name="tv_keepalive_input">%s</select></label>
<div class="help">If the pointer flickers on screen, choose a colour button instead.</div>
<label>TV IP address (optional)<input type="text" name="tv_ip" value="%s" placeholder="Found automatically"></label>
<label>Turn the TV screen off after (minutes with nothing playing)<input type="number" name="tv_screen_off_minutes" min="0" max="240" value="%s"></label>
<div class="help">The TV stays on and the picture comes back as soon as music plays. Only while the TV is showing this page. Enter 0 to never turn it off.</div>
<label class="check"><input type="checkbox" name="tv_auto_launch"%s> Wake the TV and open this app when playback starts</label>
<label>Only when music has been stopped for at least (seconds)<input type="number" name="tv_auto_launch_gap" min="0" max="3600" value="%s"></label>
<div class="help">Stops a quick pause and resume from pulling the TV away from what it's showing. Enter 0 to switch on every resume.</div>
<label>TV MAC address (optional, for waking a fully-off TV)<input type="text" name="tv_mac" value="%s" placeholder="AA:BB:CC:DD:EE:FF"></label>
<div class="help">Without this, waking still works if the TV is already on but showing something else - just not if it's fully powered off.</div>
<label class="check"><input type="checkbox" name="tv_lookup_mac"> Look up the TV's MAC address automatically</label>
<div class="help">Needs the TV to be on and already paired. Finds its IP on the network first if it doesn't already know it, then fills in both fields for you.</div>
<label class="check"><input type="checkbox" name="tv_repair"> Pair the TV again (it will ask for permission)</label>

<h2>Band logos</h2>
<label class="check"><input type="checkbox" name="band_logos"%s> Show band logos</label>
<label>Where the logo goes<select name="logo_mode">%s</select></label>
<div class="help">"Instead of the artist name" shows a larger logo on its own. Artists without a logo always show their name.</div>
<label>Still show the name for these artists (comma separated)<input type="text" name="logo_keep_name_artists" value="%s" placeholder="Foo Fighters, Nine Inch Nails" autocomplete="off"></label>
<div class="help">For logos that are a symbol and don't spell out the name. These artists get the small logo beside their name. Only matters with "Instead of the artist name".</div>
%s
<div class="help">Looks up the artist on MusicBrainz, then Fanart.tv, and shows their logo next to the artist name when one exists. Most artists don't have one.</div>
<label class="check"><input type="checkbox" name="clear_logo_cache"> Clear cached logos (look them all up again)</label>
<div class="help">Use this if a logo looks wrong or broken - it'll be re-fetched next time that artist plays.</div>
<label>Never show a logo for these artists (comma separated)<input type="text" name="logo_skip_artists" value="%s" placeholder="Coldplay, Pink Floyd" autocomplete="off"></label>
<div class="help">For when Fanart.tv's logo is a fan-made design rather than anything iconic - the artist name just shows plain, same as one with no logo at all.</div>

<h2>Page</h2>
<label>Update every (seconds)<input type="number" name="refresh_seconds" min="2" max="60" value="%s"></label>
%s

<button type="submit">Save settings</button>
</form>
%s
<p class="foot">Version %s \u00b7 <a href="%s" target="_blank" style="color:#9fb4ff">What's new</a><br>
Anyone on your home network can open this page. Saved tokens are never shown.</p>
</main></body></html>""" % (
        banner, rows, datasource_html,
        e(cfg.get("discogs_user", "") if not str(cfg.get("discogs_user", "")).startswith("your-") else ""),
        secret_field("discogs_token", "Personal access token",
                     'Needed for private collections and prices. Create one at '
                     '<a href="https://www.discogs.com/settings/developers" target="_blank">Discogs developer settings</a>.'),
        options, checked("buy_qr", False),
        checked("lastfm_enabled"),
        e(cfg.get("lastfm_user", "") if not str(cfg.get("lastfm_user", "")).startswith("your-") else ""),
        secret_field("lastfm_api_key", "API key",
                     'Use the API key, not the shared secret. Create one at '
                     '<a href="https://www.last.fm/api/account/create" target="_blank">Last.fm API accounts</a>.'),
        scrobble_html,
        checked("tv_keepalive"), checked("tv_keepalive_only_when_playing"), tv_inputs,
        e(cfg.get("tv_ip", "")), e(cfg.get("tv_screen_off_minutes", 15)),
        checked("tv_auto_launch"), e(cfg.get("tv_auto_launch_gap", 120)), e(cfg.get("tv_mac", "")),
        checked("band_logos"),
        "".join('<option value="%s"%s>%s</option>' % (v, " selected" if cfg.get("logo_mode", "beside") == v else "", label)
                for v, label in (("beside", "Beside the artist name"), ("instead", "Instead of the artist name"))),
        e(cfg.get("logo_keep_name_artists", "")),
        secret_field("fanart_api_key", "Fanart.tv API key",
                     'Create a free key at <a href="https://fanart.tv/get-an-api-key/" target="_blank">fanart.tv</a>.'),
        e(cfg.get("logo_skip_artists", "")),
        e(cfg.get("refresh_seconds", REFRESH_SECONDS)),
        cover_html,
        restart_html + backup_html + diagnostics_html,
        e(VERSION), e(CHANGELOG_URL))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/api/status"):
            TV.seen(self.client_address[0], self.headers.get("User-Agent"))
            host = (self.headers.get("Host") or "localhost").split(":")[0]
            body = json.dumps(get_status(host)).encode("utf-8")
            self._send(200, "application/json", body)
        elif self.path.startswith("/api/art"):
            try:
                data, ctype = get_art(idle="idle=" in self.path)
            except Exception:
                data, ctype = None, None
            if data:
                self._send(200, ctype, data, cache=True)
            else:
                self._send(404, "text/plain", b"No art")
        elif self.path.startswith("/api/lyrics"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

            def arg(name):
                return (q.get(name) or [""])[0]
            try:
                duration = int(float(arg("duration") or 0))
            except ValueError:
                duration = 0
            if not LYRICS_ON:
                result = {"status": "off"}
            else:
                result = LYRICS.lookup(arg("artist"), arg("title"), arg("album"), duration)
            self._send(200, "application/json", json.dumps(result).encode("utf-8"))
        elif self.path.startswith("/api/logo?") or self.path == "/api/logo":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            key = (q.get("a") or [""])[0]
            try:
                data, ctype = BAND_LOGOS.get_image(key)
            except Exception:
                data, ctype = None, None
            if data:
                self._send(200, ctype, data, cache=True)
            else:
                self._send(404, "text/plain", b"No logo")
        elif self.path.startswith("/settings/check-update"):
            UPDATES.check()
            self.send_response(302)
            self.send_header("Location", "/settings")
            self.end_headers()
        elif self.path.startswith("/settings/backup"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            with_keys = (q.get("keys") or ["0"])[0] == "1"
            body = json.dumps(make_backup(with_keys), indent=2).encode("utf-8")
            name = "nowplaying-settings-%s%s.json" % (time.strftime("%Y%m%d"), "" if with_keys else "-no-keys")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % name)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path.startswith("/settings"):
            self._send(200, "text/html; charset=utf-8", settings_page().encode("utf-8"))
        elif self.path.startswith("/lastfm/connect"):
            host = self.headers.get("Host") or "localhost:%d" % PORT
            self.send_response(302)
            self.send_header("Location", lastfm_auth_url(host))
            self.end_headers()
        elif self.path.startswith("/lastfm/callback"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            token = (q.get("token") or [""])[0]
            try:
                name = lastfm_finish_auth(token)
                restart_soon()
                msg = "Connected to Last.fm as %s. Restarting\u2026" % html.escape(name)
            except Exception as ex:
                msg = "Could not connect to Last.fm: %s" % html.escape(str(ex))
            page = ('<!DOCTYPE html><meta charset="utf-8"><meta http-equiv="refresh" content="5;url=/settings">'
                    '<body style="background:#0f1012;color:#eee;font-family:sans-serif;padding:40px">'
                    '<h2>%s</h2><p>Returning to settings\u2026</p></body>' % msg)
            self._send(200, "text/html; charset=utf-8", page.encode("utf-8"))
        elif self.path.startswith("/api/scrobble"):
            info = SCROBBLER.debug()
            info["confirmations"] = WATCH.debug()
            info["volumio_requests_since_start"] = VOLUMIO.requests
            body = json.dumps(info, indent=2).encode("utf-8")
            self._send(200, "application/json", body)
        elif self.path.startswith("/api/events"):
            self._events()
        elif self.path.startswith("/api/live"):
            body = json.dumps(LIVE.debug(), indent=2).encode("utf-8")
            self._send(200, "application/json", body)
        elif self.path.startswith("/api/tv"):
            body = json.dumps(TV.debug(), indent=2).encode("utf-8")
            self._send(200, "application/json", body)
        elif self.path.startswith("/api/logos"):
            body = json.dumps(BAND_LOGOS.debug(), indent=2).encode("utf-8")
            self._send(200, "application/json", body)
        elif self.path.startswith("/api/discogs"):
            body = json.dumps(DISCOGS.debug(), indent=2).encode("utf-8")
            self._send(200, "application/json", body)
        elif self.path.split("?", 1)[0] in ("/", "/index.html"):
            page = PAGE.replace("__VERSION__", VERSION).replace("__BUILD__", BUILD_ID)
            self._send(200, "text/html; charset=utf-8", page.encode("utf-8"))
        else:
            self._send(404, "text/plain", b"Not found")

    def _events(self):
        """Server-sent events: tell the page the moment something changes."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        with CHANGED:
            seen = CHANGES["n"]
        try:
            self.wfile.write(b"retry: 5000\n\n")
            self.wfile.flush()
            while True:
                with CHANGED:
                    CHANGED.wait(15)
                    now_n = CHANGES["n"]
                if now_n != seen:
                    seen = now_n
                    self.wfile.write(("data: %d\n\n" % now_n).encode())
                else:
                    self.wfile.write(b": still here\n\n")      # keeps the connection open
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def do_POST(self):
        if self.path.startswith("/settings/restart-volumio"):
            try:
                LIVE.command("reboot")
                result = {"ok": True, "message": "Volumio is restarting. This page will come back in a minute or two."}
            except IOError as ex:
                result = {"ok": False, "message": str(ex)}
            self._send(200, "application/json", json.dumps(result).encode("utf-8"))
        elif self.path.startswith("/settings/restore"):
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BACKUP_BYTES:
                result = {"ok": False, "message": "That file is too large to be a settings backup."}
            else:
                try:
                    result = {"ok": True, "message": restore_backup(self.rfile.read(length))
                              + " Restarting\u2026"}
                except ValueError as ex:
                    result = {"ok": False, "message": str(ex)}
            self._send(200, "application/json", json.dumps(result).encode("utf-8"))
        elif self.path.startswith("/settings"):
            length = int(self.headers.get("Content-Length") or 0)
            form = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)
            message, message_ok = save_settings(form)
            self._send(200, "text/html; charset=utf-8",
                      settings_page(saved=True, message=message, message_ok=message_ok).encode("utf-8"))
        else:
            self._send(404, "text/plain", b"Not found")

    def _send(self, code, ctype, body, cache=False):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass  # keep the logs quiet


SCROBBLER = Scrobbler()
WATCH = ScrobbleWatch()

if __name__ == "__main__":
    print("Now-playing page %s on port %d" % (VERSION, PORT))
    VOLUMIO.start()
    LIVE.start()
    STALE.start()
    UPDATES.start()
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()
