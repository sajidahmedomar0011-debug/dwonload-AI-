# -*- coding: utf-8 -*-
"""
Personal Downloader - Server  (সম্পূর্ণ নতুন সংস্করণ ২)
By SAJID AHMED

দুই স্তরের এক্সট্র্যাকশন:
  ১. yt-dlp  — হাজারো সাইটের জন্য শক্তিশালী এক্সট্র্যাক্টর (কোয়ালিটি তালিকা)
  ২. ফলব্যাক — yt-dlp ব্যর্থ হলে সরাসরি পেজের HTML থেকে ভিডিও লিঙ্ক তোলে:
       * সাধারণ: og:video / twitter:player / <video src> / JSON-LD contentUrl
       * YouTube : ytInitialPlayerResponse (watch + embed পেজ)
       * Instagram: /embed/ পেজ (লগইন ছাড়াও চলে) + video_url
       * Facebook : mbasic/m পেজ + browser_native_hd_url / playable_url
       * TikTok   : hydration JSON (playAddr) + SIGI_STATE
       * X/Twitter: syndication API (video variants)
       * সব সাইট : oEmbed দিয়ে টাইটেল + থাম্ব

API (ফ্রন্টএন্ডের সাথে একই contract):
  GET  / , /manifest.json , /sw.js , /icon-<px>.png , /favicon.ico
  GET  /api/health
  POST /api/fetch-video          {url}            → {title, thumb, medias}
  GET  /api/resolve              ?u&sel&n&conv    → {ok, mode}
  GET  /api/stream               ?u&sel&n&mode&conv&job
  GET  /api/status/<job>  ·  GET /api/file/<job>  ·  POST /api/prepare

শুরু:  python main.py
"""

import base64
import hashlib
import html
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

# Windows terminal অনেক সময় cp1252 ব্যবহার করে — শুরুতেই UTF-8 ঠিক করে দিই।
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import yt_dlp
from flask import Flask, Response, jsonify, request, send_file, send_from_directory

# ============================================================
# ১. কনফিগারেশন
# ============================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DL_DIR = os.path.join(tempfile.gettempdir(), "personal-downloader")
COOKIES_FILE = os.path.join(BASE_DIR, "cookies.txt")
INDEX_FILE = "index.html"
PORT = int(os.environ.get("PORT", 3000))
FILE_TTL = 3600

MEDIA_CACHE = {}             # resolve করা সোর্স লিঙ্ক cache (১০ মিনিট)
MEDIA_CACHE_TTL = 600
CACHE_LOCK = threading.Lock()
STREAM_CHUNK = 256 * 1024

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
MOBILE_UA = ("Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36")

HAS_FFMPEG = shutil.which("ffmpeg") is not None

app = Flask(__name__)
JOBS = {}
JOBS_LOCK = threading.Lock()


# ============================================================
# ২. কুকি ব্যবস্থাপনা (YouTube bot-check bypass — git-এ যায় না)
# ============================================================
IMPORTANT_COOKIES = (
    "SID", "HSID", "SAPISID", "__Secure-3PSID",
    "LOGIN_INFO", "VISITOR_INFO1_LIVE",
)


def netscape_valid(data):
    """কুকি ডেটা কি সঠিক Netscape cookies.txt — যাচাই করে।
    ভাঙা/বাইনারি garbage হলে False (সার্ভার কুকি ছাড়াই চলবে)।"""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    count = 0
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#HttpOnly_"):
            s = s[len("#HttpOnly_"):]
        elif s.startswith("#"):
            continue
        parts = s.split("\t")
        if len(parts) != 7:
            return False
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", parts[4]):
            return False
        if not all(32 <= ord(ch) < 127 for ch in parts[6]):
            return False
        count += 1
    return count > 0


def load_cookies():
    """env (YT_COOKIES_B64) থেকে কুকি লোড — যাচাই করেই ব্যবহার হয়।"""
    b64 = os.environ.get("YT_COOKIES_B64", "").strip()
    if b64:
        try:
            raw = base64.b64decode(b64)
            if netscape_valid(raw):
                with open(COOKIES_FILE, "wb") as fh:
                    fh.write(raw)
                print("✅ YouTube cookies লোড হয়েছে (env)", flush=True)
            else:
                print("⚠️ env cookies অবৈধ ফরম্যাট — উপেক্ষা", flush=True)
        except Exception as exc:
            print("⚠️ env cookies ডিকোড ব্যর্থ:", exc, flush=True)

    if os.path.exists(COOKIES_FILE):
        try:
            with open(COOKIES_FILE, "rb") as fh:
                raw = fh.read()
        except OSError:
            raw = b""
        if netscape_valid(raw):
            names = set(re.findall(
                r"\t([A-Za-z0-9_\-]+)\t[^\t]*$", raw.decode("utf-8", "replace"), re.M))
            found = [c for c in IMPORTANT_COOKIES if c in names]
            print(f"🍪 cookies ব্যবহার হবে ({', '.join(found) or 'কোনোটি নেই'})",
                  flush=True)
            return COOKIES_FILE
        print("⚠️ cookies.txt অবৈধ — কুকি ছাড়াই চলা হচ্ছে", flush=True)
    return None


COOKIES = load_cookies()


# ============================================================
# ৩. HTTP সহায়ক ফাংশন (ফলব্যাক এক্সট্র্যাক্টরের জন্য)
# ============================================================
def clean_err(exc):
    """এরর থেকে পরিষ্কার, পাঠযোগ্য মেসেজ।"""
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(exc)).strip().splitlines()
    msg = text[-1] if text else "অজানা সমস্যা হয়েছে"
    if "Netscape" in msg:
        return "কুকি ফাইলে সমস্যা — সার্ভার কুকি ছাড়া চলছে"
    return msg[:220]


def http_text(url, referer=None, timeout=20, limit=8_000_000, ua=BROWSER_UA):
    """ব্রাউজার ছদ্মবেশে পেজ আনে (gzip সহ, redirect অনুসরণ)।"""
    headers = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/json,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(limit)
        ctype = resp.headers.get("Content-Type", "")
    enc = "utf-8"
    m = re.search(r"charset=([\w\-]+)", ctype, re.I)
    if m:
        enc = m.group(1)
    return data.decode(enc, "replace")


def scan_json(text, start):
    """text[start] থেকে একটি JSON অবজেক্ট/স্ট্রিং পড়ে (balanced, string-safe)।"""
    try:
        obj, _ = json.JSONDecoder().raw_decode(text, start)
        return obj
    except Exception:
        return None


def unescape_url(u):
    """JSON/HTML-তে escape করা লিঙ্ক ফিরিয়ে আনে (\\/ \\u0026 \\u002F ...)।"""
    u = (u.replace("\\/", "/").replace("\\u002F", "/").replace("\\u002f", "/")
          .replace("\\u0026", "&").replace("\\u003D", "=").replace("\\u003d", "=")
          .replace("\\u003A", ":").replace("\\u003a", ":")
          .replace("&amp;", "&").replace("\\/", "/"))
    return u


MEDIA_EXT = ("mp4", "m3u8", "mpd", "webm", "m4a", "mp3", "mov", "mkv")
DIRECT_RE = re.compile(
    r"https?://[^\s\"'<>\\]+?\.(?:%s)(?:\?[^\s\"'<>\\]*)?" % "|".join(MEDIA_EXT),
    re.I)


def ext_of(url):
    """URL থেকে ফাইল এক্সটেনশন (না পেলে None)।"""
    try:
        path = urllib.parse.urlparse(url).path.lower()
    except Exception:
        return None
    for e in MEDIA_EXT:
        if path.endswith("." + e):
            return e
    return None


def is_direct_media(url):
    """সরাসরি মিডিয়া লিঙ্ক কিনা (mp4/m3u8/...)।"""
    e = ext_of(url or "")
    if e in ("mp4", "m3u8", "mpd", "webm", "m4a", "mp3"):
        return True
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
    except Exception:
        return False
    # Google video stream-এর পাথে এক্সটেনশন থাকে না
    return "videoplayback" in url or "googlevideo.com" in host


def guess_height(url):
    """URL থেকে রেজোলিউশন অনুমান (720p / _1080 / 1280x720 ...)।"""
    for pat in (r"(\d{3,4})p\b", r"[/_-](\d{3,4})[_.\-/]",
                r"(\d{3,4})x(\d{3,4})", r"/(\d{3,4})/"):
        m = re.search(pat, url, re.I)
        if m:
            h = int(m.group(1))
            if 144 <= h <= 4320:
                return h
            if m.lastindex and m.lastindex >= 2:
                h2 = int(m.group(2))
                if 144 <= h2 <= 4320:
                    return h2
    return 0


def norm_links(raw):
    """লিঙ্ক তালিকা পরিষ্কার করে: ডুপ্লিকেট বাদ, সাজানো, মানসম্পন্ন করা।"""
    out, seen = [], set()
    for lk in raw:
        if isinstance(lk, str):
            lk = {"url": lk}
        u = unescape_url((lk.get("url") or "").strip())
        if not u.startswith("http") or u in seen:
            continue
        # মিডিয়া নয় এমন লিঙ্ক বাদ (থাম্ব/স্ক্রিপ্ট/লোগো)
        if not ext_of(u) and not is_direct_media(u):
            continue
        seen.add(u)
        h = int(lk.get("height") or guess_height(u) or 0)
        quality = lk.get("quality") or (f"{h}p" if h else "Video")
        out.append({
            "url": u,
            "height": h,
            "quality": str(quality),
            "ext": lk.get("ext") or ext_of(u) or "mp4",
            "force": lk.get("force"),
        })
    out.sort(key=lambda x: -x["height"])
    return out


def page_meta(text):
    """পেজ থেকে (title, thumb) — og:/twitter:/<title>।"""
    title = None
    for pat in (r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title',
                r'<meta[^>]+name=["\']twitter:title["\'][^>]+content=["\']([^"\']+)'):
        m = re.search(pat, text, re.I)
        if m:
            title = html.unescape(m.group(1)).strip()
            break
    if not title:
        m = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
        if m:
            title = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()[:120]
    thumb = None
    for pat in (r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image'):
        m = re.search(pat, text, re.I)
        if m:
            thumb = unescape_url(m.group(1))
            break
    return title, thumb


def head_size(url):
    """CDN HEAD রিকোয়েস্ট করে ফাইল সাইজ (ব্যর্থ হলে 0)।"""
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": BROWSER_UA}, method="HEAD")
        with urllib.request.urlopen(req, timeout=6) as resp:
            cl = resp.headers.get("Content-Length") or ""
            return int(cl) if cl.isdigit() else 0
    except Exception:
        return 0


# ============================================================
# ৪. oEmbed — টাইটেল + থাম্ব (সব বড় সাইট সমর্থিত)
# ============================================================
OEMBED_SITES = (
    ("youtube.com", "https://www.youtube.com/oembed?url={u}&format=json"),
    ("youtu.be", "https://www.youtube.com/oembed?url={u}&format=json"),
    ("instagram.com", "https://api.instagram.com/oembed?url={u}"),
    ("facebook.com", "https://www.facebook.com/plugins/video/oembed/?url={u}"),
    ("fb.watch", "https://www.facebook.com/plugins/video/oembed/?url={u}"),
    ("tiktok.com", "https://www.tiktok.com/oembed?url={u}"),
    ("twitter.com", "https://publish.twitter.com/oembed?url={u}"),
    ("x.com", "https://publish.twitter.com/oembed?url={u}"),
    ("pinterest.", "https://api.pinterest.com/oembed.json?url={u}"),
    ("vimeo.com", "https://vimeo.com/api/oembed.json?url={u}"),
    ("dailymotion.com", "https://api.dailymotion.com/oembed?url={u}&format=json"),
    ("reddit.com", "https://www.reddit.com/oembed?url={u}"),
    ("twitch.tv", "https://api.twitch.tv/v5/oembed?url={u}"),
    ("likee.video", "https://likee.video/oembed?url={u}"),
)


def oembed_meta(url):
    """oEmbed দিয়ে {title, thumb} — না পেলে None।"""
    host = urllib.parse.urlparse(url).netloc.lower()
    for key, tmpl in OEMBED_SITES:
        if key in host:
            try:
                text = http_text(tmpl.format(u=urllib.parse.quote(url, safe="")),
                                 timeout=10, limit=400_000)
                data = json.loads(text)
                return {
                    "title": data.get("title"),
                    "thumb": data.get("thumbnail_url") or data.get("thumbnail_url2"),
                }
            except Exception:
                return None
    return None


# ============================================================
# ৫. yt-dlp কোর (প্রাথমিক এক্সট্র্যাক্টর)
# ============================================================
def base_opts():
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 30,
    }
    if shutil.which("node") or shutil.which("deno"):
        opts["js_runtimes"] = {"deno": {}, "node": {}}
        opts["remote_components"] = ["ejs:github"]
    if COOKIES:
        opts["cookiefile"] = COOKIES
    return opts


def build_attempts(url, selector):
    """কোন কোন কৌশলে চেষ্টা করা হবে — (extractor, client, format)।"""
    generic = "bestvideo*+bestaudio/best" if HAS_FFMPEG else "best"
    attempts = []
    if "youtu" in url:
        for client in ([["android_creator"], None, ["web_embedded"], ["android_vr"],
                        ["tv", "web_safari"], ["ios"], ["mweb"]]):
            attempts.append(("youtube", client, selector))
            attempts.append(("youtube", client, generic))
    elif "vimeo" in url:
        # ডিফল্ট web client লগইন চায় → html5/ios/android দিয়ে চলে
        for client in (None, ["html5"], ["ios"], ["android"]):
            attempts.append(("vimeo", client, selector))
            attempts.append(("vimeo", client, generic))
    else:
        attempts.append((None, None, selector))
        attempts.append((None, None, generic))

    seen, uniq = set(), []
    for site, client, fmt in attempts:
        key = (site, tuple(client) if client else None, fmt)
        if key not in seen:
            seen.add(key)
            uniq.append((site, client, fmt))
    return uniq


def attempt_opts(url, selector, for_download=False, **extra):
    for site, client, fmt in build_attempts(url, selector):
        opts = {**base_opts(), "format": fmt}
        if not for_download:
            opts["skip_download"] = True
        opts.update(extra)
        if client and site:
            opts["extractor_args"] = {site: {"player_client": client}}
        yield opts


def _client_label(opts):
    args = opts.get("extractor_args") or {}
    for _site, cfg in (args or {}).items():
        clients = (cfg or {}).get("player_client")
        if clients:
            return "+".join(clients)
    return "default"


def extract(url, selector, label="Fetch", **extra):
    """yt-dlp দিয়ে সব client চেষ্টা করে; সব ব্যর্থ হলে শেষ এরর ফেলে দেয়।"""
    last_error = None
    for opts in attempt_opts(url, selector, **extra):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                return ydl.extract_info(url, download=False)
        except Exception as exc:
            last_error = exc
            print(f"[{label}] client={_client_label(opts)} -> {clean_err(exc)}",
                  flush=True)
    raise last_error or RuntimeError("লিঙ্ক পড়া যায়নি")


def first_entry(info):
    if info and info.get("entries"):
        return next((e for e in info["entries"] if e), None)
    return info


def safe_name(text, fallback="video"):
    text = re.sub(r"[^\wঀ-৿\- ]+", "", text or "").strip()
    text = re.sub(r"\s+", "_", text)[:50]
    return text or fallback


def find_free_port(preferred):
    for port in [preferred, 3001, 5000, 8080, 8000, 8888, 5050, 4000, 9000]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("0.0.0.0", port))
            return port
        except OSError:
            continue
        finally:
            sock.close()
    raise SystemExit("কোনো ফাঁকা পোর্ট পাওয়া যায়নি!")


# ============================================================
# ৬. ফলব্যাক এক্সট্র্যাক্টর — yt-dlp ছাড়া সরাসরি পেজ থেকে
# ============================================================
def links_from_text(text):
    """যেকোনো HTML/JS থেকে সরাসরি মিডিয়া লিঙ্ক খোঁজে।"""
    raw = []
    # og:video / twitter:player:stream মেটা
    for m in re.finditer(
            r"<meta[^>]+(?:property|name)=[\"'](?:og:video(?::secure_url|:url)?|"
            r"twitter:player:stream|video)[\"'][^>]+content=[\"']([^\"']+)[\"']",
            text, re.I):
        raw.append(m.group(1))
    for m in re.finditer(
            r"<meta[^>]+content=[\"']([^\"']+)[\"'][^>]+(?:property|name)=[\"']"
            r"(?:og:video(?::secure_url|:url)?|twitter:player:stream)[\"']",
            text, re.I):
        raw.append(m.group(1))
    # <video src> / <source src>
    for m in re.finditer(r"<(?:video|source)[^>]+src=[\"']([^\"']+)[\"']", text, re.I):
        raw.append(m.group(1))
    # JSON-LD contentUrl
    for m in re.finditer(r"[\"']contentUrl[\"']\s*:\s*[\"']([^\"']+)[\"']", text):
        raw.append(m.group(1))
    # সাইট-নির্দিষ্ট কী (Instagram/Facebook/TikTok/Pinterest ...)
    for m in re.finditer(
            r"[\"'](?:video_url|videoUrl|video_url_list|playAddr|downloadAddr|"
            r"browser_native_hd_url|browser_native_sd_url|playable_url|"
            r"playableUrl|download_url|videoSource|srcNoWatermark)[\"']\s*:\s*"
            r"[\"']([^\"']+)[\"']", text):
        raw.append(m.group(1))
    # সাধারণ সব mp4/m3u8 লিঙ্ক
    raw.extend(DIRECT_RE.findall(text))
    return norm_links([{"url": u} for u in raw])


# ---------- YouTube ----------
def extract_youtube(url):
    """ytInitialPlayerResponse পড়ে (watch → m.youtube → embed)।"""
    vid = None
    m = re.search(r"(?:youtu\.be/|[?&]v=|shorts/|embed/|live/)([A-Za-z0-9_\-]{6,})",
                  url)
    if m:
        vid = m.group(1)
    pages = []
    if vid:
        pages = [
            f"https://www.youtube.com/watch?v={vid}",
            f"https://m.youtube.com/watch?v={vid}",
            f"https://www.youtube.com/embed/{vid}",
        ]
    else:
        pages = [url]

    for page in pages:
        try:
            text = http_text(page, referer="https://www.youtube.com/", timeout=18)
        except Exception:
            continue

        obj = None
        for m2 in re.finditer(
                r"(?:ytInitialPlayerResponse|window\[['\"]ytInitialPlayerResponse['\"]\])"
                r"\s*=\s*", text):
            pos = m2.end()
            while pos < len(text) and text[pos].isspace():
                pos += 1
            if pos < len(text) and text[pos] in "{[":
                obj = scan_json(text, pos)
                if obj:
                    break
        if not obj:
            m2 = re.search(r"[\"']playerResponse[\"']\s*:\s*[\"']", text)
            if m2:
                val = scan_json(text, m2.end() - 1)
                if isinstance(val, str):
                    try:
                        obj = json.loads(val)
                    except Exception:
                        obj = None
        if not isinstance(obj, dict):
            continue

        sd = obj.get("streamingData") or {}
        combined, adaptive = [], []
        for f in (sd.get("formats") or []):
            u = f.get("url")
            if u:
                combined.append({"url": u, "height": f.get("height") or 0,
                                 "ext": f.get("ext") or ext_of(u) or "mp4"})
        for f in (sd.get("adaptiveFormats") or []):
            u = f.get("url")
            if u and f.get("vcodec") not in (None, "none"):
                adaptive.append({"url": u, "height": f.get("height") or 0,
                                 "ext": f.get("ext") or ext_of(u) or "mp4"})
        if sd.get("hlsUrl"):
            adaptive.append({"url": sd["hlsUrl"], "height": 0,
                             "quality": "HLS", "ext": "m3u8"})

        links = norm_links(combined + adaptive)
        if links:
            vd = obj.get("videoDetails") or {}
            title = vd.get("title")
            thumb = None
            thumbs = ((vd.get("thumbnail") or {}).get("thumbnails") or [])
            if thumbs:
                thumb = thumbs[-1].get("url")
            return {"title": title, "thumb": thumb, "links": links}
    return None


# ---------- Instagram ----------
def extract_instagram(url):
    m = re.search(r"/(?:p|reel|reels|tv)/([A-Za-z0-9_\-]+)", url)
    if not m:
        return None
    code = m.group(1)
    pages = [
        f"https://www.instagram.com/p/{code}/embed/captioned/",
        f"https://www.instagram.com/reel/{code}/embed/",
        url,
    ]
    for page in pages:
        try:
            text = http_text(page, referer="https://www.instagram.com/",
                             timeout=16)
        except Exception:
            continue
        links = links_from_text(text)
        if links:
            title, thumb = page_meta(text)
            if not title:
                m2 = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
                if m2:
                    title = html.unescape(re.sub(r"\s+", " ", m2.group(1))).strip()
            return {"title": title, "thumb": thumb, "links": links}
    return None


# ---------- Facebook ----------
def extract_facebook(url):
    pages = [url]
    for old in ("https://www.facebook.com", "https://m.facebook.com",
                "https://web.facebook.com"):
        if url.startswith(old):
            rest = url[len(old):]
            pages += [f"https://mbasic.facebook.com{rest}",
                      f"https://m.facebook.com{rest}"]
            break
    for page in pages:
        for ua in (BROWSER_UA, MOBILE_UA):
            try:
                text = http_text(page, referer="https://www.facebook.com/",
                                 timeout=16, ua=ua)
            except Exception:
                continue
            links = links_from_text(text)
            if links:
                title, thumb = page_meta(text)
                return {"title": title, "thumb": thumb, "links": links}
    return None


# ---------- TikTok ----------
def extract_tiktok(url):
    try:
        text = http_text(url, referer="https://www.tiktok.com/", timeout=16)
    except Exception:
        return None

    # আধুনিক hydration JSON
    m = re.search(
        r"__UNIVERSAL_DATA_FOR_HYDRATION__[^>]*>(\{.*?\})</script>", text, re.S)
    if m:
        try:
            data = json.loads(m.group(1))
            scope = data.get("__DEFAULT_SCOPE__") or {}
            detail = (scope.get("webapp.video-detail") or {})
            item = ((detail.get("itemInfo") or {}).get("itemStruct") or {})
            video = item.get("video") or {}
            raw = []
            for key in ("playAddr", "downloadAddr"):
                if video.get(key):
                    raw.append({"url": video[key]})
            for fmt in (video.get("bitrateInfo") or []):
                u = ((fmt.get("PlayAddr") or {}).get("UrlList") or [None])[0]
                if u:
                    raw.append({"url": u})
            links = norm_links(raw)
            if links:
                title = ((item.get("desc") or "") or None)
                thumb = None
                imgs = item.get("cover") or {}
                if isinstance(imgs, dict):
                    thumb = imgs.get("urlList") and imgs["urlList"][0]
                return {"title": title, "thumb": thumb, "links": links}
        except Exception:
            pass

    # পুরনো SIGI_STATE
    m = re.search(r"<script[^>]*id=[\"']SIGI_STATE[\"'][^>]*>(\{.*?\})</script>",
                  text, re.S)
    if m:
        try:
            data = json.loads(m.group(1))
            items = (data.get("ItemModule") or {})
            for _k, v in items.items():
                video = v.get("video") or {}
                raw = []
                for key in ("playAddr", "downloadAddr", "noWatermark"):
                    if video.get(key):
                        raw.append({"url": video[key]})
                links = norm_links(raw)
                if links:
                    return {"title": v.get("desc"), "thumb": None, "links": links}
        except Exception:
            pass

    links = links_from_text(text)
    if links:
        title, thumb = page_meta(text)
        return {"title": title, "thumb": thumb, "links": links}
    return None


# ---------- X / Twitter ----------
def _b36(num):
    """JS Number.toString(36) — সমতুল্য (ভিন্ন ভাষা, একই ফল)।"""
    chars = "0123456789abcdefghijklmnopqrstuvwxyz"
    i, frac = int(num), num - int(num)
    int_part = "0" if i == 0 else ""
    while i > 0:
        i, r = divmod(i, 36)
        int_part = chars[r] + int_part
    out = int_part
    for _ in range(12):
        frac *= 36
        d = int(frac)
        out += chars[d]
        frac -= d
    return out


def extract_twitter(url):
    m = re.search(r"(?:twitter|x)\.com/[^/]+/status/(\d+)", url)
    if not m:
        return None
    sid = m.group(1)
    try:
        token = re.sub(r"(0+|\.)", "", _b36((int(sid) / 1e15) * math.pi))
        api = (f"https://cdn.syndication.twimg.com/tweet-result"
               f"?id={sid}&token={token}")
        data = json.loads(http_text(api, referer="https://twitter.com/",
                                    timeout=14, limit=3_000_000))
    except Exception:
        data = None

    raw, title, thumb = [], None, None
    if isinstance(data, dict):
        title = data.get("text")
        photos = data.get("photos") or []
        if photos:
            thumb = photos[0].get("url")
        media = data.get("mediaDetails") or data.get("media") or []
        for item in media:
            if item.get("type") not in ("video", "animated_gif"):
                continue
            for v in (item.get("video_info") or {}).get("variants") or []:
                if v.get("url"):
                    raw.append({"url": v["url"],
                                "ext": "mp4" if v.get("content_type") == "video/mp4"
                                else None})
        video = data.get("video") or {}
        for v in video.get("variants") or []:
            if v.get("src"):
                raw.append({"url": v["src"]})

    links = norm_links(raw)
    if links:
        return {"title": title, "thumb": thumb, "links": links}

    # পেজ থেকে চূড়ান্ত চেষ্টা
    try:
        text = http_text(url, referer="https://twitter.com/", timeout=14)
        links = links_from_text(text)
        if links:
            t, th = page_meta(text)
            return {"title": t or title, "thumb": th or thumb, "links": links}
    except Exception:
        pass
    return None


# ---------- Vimeo ----------
def extract_vimeo(url):
    """Vimeo player-config API — লগইন ছাড়াই progressive mp4 পাওয়া যায়।"""
    m = re.search(r"vimeo\.com/(?:video/)?(\d+)", url)
    if not m:
        return None
    vid = m.group(1)
    apis = [f"https://player.vimeo.com/video/{vid}/config",
            f"https://vimeo.com/api/oembed.json?url=https%3A//vimeo.com/{vid}"]
    for api in apis:
        try:
            data = json.loads(http_text(api, referer="https://vimeo.com/",
                                        timeout=14, limit=4_000_000))
        except Exception:
            continue
        raw = []
        prog = ((data.get("request") or {}).get("files") or {}).get("progressive")
        if isinstance(prog, list):
            for p in prog:
                if isinstance(p, dict) and p.get("url"):
                    raw.append({"url": p["url"],
                                "height": p.get("height") or 0,
                                "quality": p.get("quality")})
        if not raw and data.get("url"):          # oEmbed ফলে media_url থাকলে
            raw.append({"url": data.get("url")})
        links = norm_links(raw)
        if links:
            clip = data.get("clip") or {}
            title = clip.get("name") or data.get("title")
            thumb = None
            pics = (clip.get("pictures") or {}).get("sizes") or []
            if pics:
                thumb = pics[-1].get("link")
            if not thumb:
                thumb = data.get("thumbnail_url")
            return {"title": title, "thumb": thumb, "links": links}

    # শেষ চেষ্টা: ওয়াচ পেজ থেকে
    try:
        text = http_text(url, referer="https://vimeo.com/", timeout=14)
    except Exception:
        return None
    links = links_from_text(text)
    if links:
        title, thumb = page_meta(text)
        return {"title": title, "thumb": thumb, "links": links}
    return None


# ---------- Dailymotion ----------
def extract_dailymotion(url):
    m = re.search(r"dailymotion\.com/(?:video|embed/video)/([\w]+)", url)
    if not m:
        return None
    vid = m.group(1)
    pages = [
        f"https://www.dailymotion.com/player/metadata/video/{vid}",
        f"https://www.dailymotion.com/embed/video/{vid}",
        url,
    ]
    for page in pages:
        try:
            text = http_text(page, referer="https://www.dailymotion.com/",
                             timeout=14, limit=5_000_000)
        except Exception:
            continue
        # player metadata JSON: qualities → [{url, type}]
        try:
            data = json.loads(text)
            raw = []
            for _q, arr in (data.get("qualities") or {}).items():
                for it in (arr or []):
                    if isinstance(it, dict) and it.get("url"):
                        raw.append({"url": it["url"]})
                    elif isinstance(it, str) and it.startswith("http"):
                        raw.append({"url": it})
            links = norm_links(raw)
            if links:
                return {"title": data.get("title"),
                        "thumb": data.get("poster") or data.get("thumbnail_url"),
                        "links": links}
        except Exception:
            pass
        links = links_from_text(text)
        if links:
            title, thumb = page_meta(text)
            return {"title": title, "thumb": thumb, "links": links}
    return None


# ---------- সাধারণ (যেকোনো সাইট) ----------
def extract_generic(url):
    """og:video / <video> / JSON-LD / সরাসরি mp4 লিঙ্ক।"""
    try:
        text = http_text(url, timeout=18)
    except Exception:
        return None
    links = links_from_text(text)
    if not links:
        # পেজে iframe/player লিঙ্ক থাকলে সেই প্লেয়ার পেজও খতিয়ে দেখি
        for pat, fn in ((r"https?://player\.vimeo\.com/video/\d+[^\s\"'<>]*",
                         extract_vimeo),
                        (r"https?://www\.dailymotion\.com/embed/video/[\w]+"
                         r"[^\s\"'<>]*", extract_dailymotion)):
            m = re.search(pat, text)
            if m:
                try:
                    sub = fn(m.group(0))
                except Exception:
                    sub = None
                if sub and sub.get("links"):
                    title, thumb = page_meta(text)
                    return {"title": sub.get("title") or title,
                            "thumb": sub.get("thumb") or thumb,
                            "links": sub["links"]}
        return None
    title, thumb = page_meta(text)
    return {"title": title, "thumb": thumb, "links": links}


SITE_EXTRACTORS = (
    ("youtube.com", extract_youtube),
    ("youtu.be", extract_youtube),
    ("instagram.com", extract_instagram),
    ("facebook.com", extract_facebook),
    ("fb.watch", extract_facebook),
    ("tiktok.com", extract_tiktok),
    ("twitter.com", extract_twitter),
    ("x.com", extract_twitter),
    ("vimeo.com", extract_vimeo),
    ("dailymotion.com", extract_dailymotion),
)


def fallback_extract(url):
    """yt-dlp ব্যর্থ হলে সাইট-ভিত্তিক ফলব্যাক চালায়।
    ফলাফল: {"title", "thumb", "links":[{url,height,quality,ext}]} বা None।"""
    host = urllib.parse.urlparse(url).netloc.lower()

    for key, fn in SITE_EXTRACTORS:
        if host == key or host.endswith("." + key):
            try:
                result = fn(url)
            except Exception as exc:
                print(f"[Fallback:{key}] {clean_err(exc)}", flush=True)
                result = None
            if result and result.get("links"):
                print(f"[Fallback:{key}] {len(result['links'])}টি লিঙ্ক পাওয়া গেছে",
                      flush=True)
                return result

    # সাধারণ সব সাইট
    try:
        result = extract_generic(url)
    except Exception as exc:
        print(f"[Fallback:generic] {clean_err(exc)}", flush=True)
        result = None
    if result and result.get("links"):
        print(f"[Fallback:generic] {len(result['links'])}টি লিঙ্ক পাওয়া গেছে",
              flush=True)
        return result

    # শেষ সহায়তা: oEmbed দিয়ে অন্তত টাইটেল/থাম্ব
    meta = oembed_meta(url)
    if meta:
        return {"title": meta.get("title"), "thumb": meta.get("thumb"), "links": []}
    return None


def _pick_link(links, selector="best"):
    """selector অনুযায়ী সেরা লিঙ্ক বেছে নেয় (height=1080 মিল খোঁজে)।"""
    if not links:
        return None
    want = None
    m = re.search(r"height=(\d+)", selector or "")
    if m:
        want = int(m.group(1))
    if want:
        for lk in links:
            if lk.get("height") == want:
                return lk
        for lk in links:
            if lk.get("height") and lk["height"] <= want:
                return lk
    return links[0]


# ============================================================
# ৭. সার্ভার রুট — স্ট্যাটিক + PWA + health
# ============================================================
@app.get("/")
def home():
    return send_from_directory(BASE_DIR, INDEX_FILE)


@app.get("/favicon.ico")
def favicon():
    return "", 204


@app.get("/manifest.json")
def pwa_manifest():
    resp = send_from_directory(BASE_DIR, "manifest.json")
    resp.headers["Content-Type"] = "application/manifest+json; charset=utf-8"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/sw.js")
def service_worker():
    resp = send_from_directory(BASE_DIR, "sw.js")
    resp.headers["Content-Type"] = "application/javascript; charset=utf-8"
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/icon-<int:px>.png")
def pwa_icon(px):
    if px not in (192, 512):
        return "", 404
    return send_from_directory(BASE_DIR, f"icon-{px}.png")


@app.get("/api/health")
def health():
    return jsonify(
        ok=True,
        ffmpeg=HAS_FFMPEG,
        yt_dlp=yt_dlp.version.__version__,
        node=bool(shutil.which("node")),
        deno=bool(shutil.which("deno")),
        cookies=bool(COOKIES),
        fallback=True,
        sites=["youtube", "instagram", "facebook", "tiktok", "x",
               "vimeo", "dailymotion", "reddit", "pinterest", "others"],
    )


# ============================================================
# ৮. /api/fetch-video — কোয়ালিটির তালিকা
# ============================================================
def medias_from_info(info, url):
    """yt-dlp-র formats থেকে কোয়ালিটি তালিকা বানায়।"""
    fmts = info.get("formats") or []
    has_video = lambda f: f.get("vcodec") not in (None, "none")
    has_audio = lambda f: f.get("acodec") not in (None, "none")
    fsize = lambda f: f.get("filesize") or f.get("filesize_approx") or 0

    best_combined, best_video, best_audio = {}, {}, 0
    for f in fmts:
        size = fsize(f)
        if not size:
            continue
        if has_video(f) and has_audio(f) and f.get("height"):
            best_combined[f["height"]] = max(best_combined.get(f["height"], 0), size)
        elif has_video(f) and f.get("height"):
            best_video[f["height"]] = max(best_video.get(f["height"], 0), size)
        elif has_audio(f):
            best_audio = max(best_audio, size)

    def size_for(h):
        merged = (best_video[h] + best_audio) if best_video.get(h) else 0
        return max(best_combined.get(h, 0), merged)

    if HAS_FFMPEG:
        heights = {f["height"] for f in fmts if f.get("height") and has_video(f)}
    else:
        heights = {f["height"] for f in fmts
                   if f.get("height") and has_video(f) and has_audio(f)}

    medias = []
    for h in sorted(heights, reverse=True):
        if HAS_FFMPEG:
            selector = (f"bestvideo[height={h}]+bestaudio/best[height={h}]/"
                        f"best[height<={h}]/best")
        else:
            selector = f"best[height<={h}][acodec!=none]/best[height<={h}]/best"
        medias.append({
            "url": url, "quality": f"{h}p", "extension": "mp4",
            "selector": selector, "size": size_for(h),
        })

    if not medias:
        # সরাসরি লিঙ্ক থাকলে (generic extractor) সেটাই দিই
        direct = info.get("url")
        if direct and is_direct_media(direct):
            medias.append({
                "url": direct, "quality": "Video",
                "extension": ext_of(direct) or "mp4",
                "selector": "direct",
                "size": info.get("filesize") or info.get("filesize_approx") or 0,
            })
        else:
            medias.append({"url": url, "quality": "Best", "extension": "mp4",
                           "selector": "best", "size": 0})

    if any(has_audio(f) for f in fmts) or fmts == []:
        if medias and medias[-1]["extension"] in ("mp4", "m4a"):
            medias.append({
                "url": url, "quality": "Audio", "extension": "m4a",
                "selector": "bestaudio[ext=m4a]/bestaudio/best",
                "size": best_audio,
            })
            if HAS_FFMPEG:
                medias.append({
                    "url": url, "quality": "MP3", "extension": "mp3",
                    "selector": "bestaudio[ext=m4a]/bestaudio/best",
                    "conv": "mp3", "size": best_audio,
                })
    return medias


def medias_from_links(links, probe=True):
    """ফলব্যাকের সরাসরি লিঙ্ক থেকে কোয়ালিটি তালিকা।"""
    medias, seen = [], set()
    for lk in links:
        if lk["quality"] in seen:
            continue
        seen.add(lk["quality"])
        medias.append({
            "url": lk["url"],
            "quality": lk["quality"],
            "extension": lk["ext"],
            "selector": "direct",
            "size": lk.get("size") or 0,
        })
    if not medias:
        return []

    if probe:  # সাইজ জানার জন্য সর্বোচ্চ ৩টি HEAD
        for m in medias[:3]:
            if not m["size"]:
                m["size"] = head_size(m["url"])

    if HAS_FFMPEG:
        base = next((m for m in medias
                     if m["extension"] in ("mp4", "m4a", "m3u8", "webm")), medias[0])
        medias.append({
            "url": base["url"], "quality": "MP3", "extension": "mp3",
            "selector": "direct", "conv": "mp3", "size": 0,
        })
    return medias


@app.post("/api/fetch-video")
def fetch_video():
    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()

    if not url:
        return jsonify(error="URL প্রদান করুন!"), 400
    if not re.match(r"^https?://", url, re.I):
        return jsonify(error="সঠিক লিঙ্ক দিন (http/https দিয়ে শুরু হতে হবে)"), 400

    # ধাপ ১: yt-dlp
    info = None
    try:
        info = first_entry(extract(url, "best", label="Fetch"))
    except Exception as exc:
        print("[Fetch] yt-dlp ব্যর্থ ->", clean_err(exc), flush=True)

    if info:
        medias = medias_from_info(info, url)
        if medias:
            return jsonify(
                title=info.get("title") or "ডাউনলোড রেডি!",
                thumb=info.get("thumbnail"),
                medias=medias,
            )

    # ধাপ ২: ফলব্যাক (সরাসরি পেজ বিশ্লেষণ)
    result = fallback_extract(url)
    if result and result.get("links"):
        medias = medias_from_links(result["links"])
        if medias:
            title = result.get("title")
            thumb = result.get("thumb")
            if not title or not thumb:
                meta = oembed_meta(url) or {}
                title = title or meta.get("title")
                thumb = thumb or meta.get("thumb")
            return jsonify(
                title=title or "ডাউনলোড রেডি!",
                thumb=thumb,
                medias=medias,
            )

    if result and not result.get("links"):
        # শুধু মেটা পাওয়া গেছে — ভিডিও পাওয়া যায়নি
        return jsonify(
            error="ভিডিওর লিঙ্ক বের করা গেল না — ভিডিওটি প্রাইভেট/লগইন-আসক্ত "
                  "হতে পারে, অন্য লিঙ্ক দিয়ে চেষ্টা করুন",
            title=result.get("title"), thumb=result.get("thumb"),
        ), 502

    return jsonify(error="এই লিঙ্ক থেকে ভিডিও বের করা যায়নি — লিঙ্কটি সঠিক "
                        "কিনা দেখুন অথবা অন্য সাইটের লিঙ্ক দিন"), 502


# ============================================================
# ৯. জব ব্যবস্থাপনা — সার্ভারে ডাউনলোড + প্রগ্রেস
# ============================================================
def ensure_dl_dir():
    try:
        os.makedirs(DL_DIR, exist_ok=True)
        return True
    except OSError as exc:
        print("[Dir Error]", exc, flush=True)
        return False


def cleanup_old_files():
    if not ensure_dl_dir():
        return
    now = time.time()
    try:
        names = os.listdir(DL_DIR)
    except OSError as exc:
        print("[Cleanup Error]", exc, flush=True)
        return
    for name in names:
        path = os.path.join(DL_DIR, name)
        try:
            if now - os.path.getmtime(path) > FILE_TTL:
                os.remove(path)
        except OSError:
            pass


def _job_set(job_id, **fields):
    if not job_id:
        return
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job:
            job.update(fields)


def _job_fail(job_id, err):
    if not job_id:
        return
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job and job["status"] != "done":
            job["status"], job["error"] = "error", err


def prune_jobs():
    now = time.time()
    with JOBS_LOCK:
        for old in [k for k, v in JOBS.items() if now - v.get("ts", now) > FILE_TTL]:
            del JOBS[old]


def _picked_file(token):
    try:
        files = [f for f in os.listdir(DL_DIR)
                 if f.startswith(token + ".") and not f.endswith((".part", ".ytdl"))]
    except OSError:
        return None
    if not files:
        return None
    return os.path.join(DL_DIR, max(
        files, key=lambda f: os.path.getsize(os.path.join(DL_DIR, f))))


def stream_headers(url):
    """সোর্স CDN-এ পাঠানো হেডার (UA + প্রয়োজনে Referer)।"""
    h = {"User-Agent": BROWSER_UA}
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
    except Exception:
        return h
    if "instagram" in host or "cdninstagram" in host:
        h["Referer"] = "https://www.instagram.com/"
    elif "facebook" in host or "fbcdn" in host:
        h["Referer"] = "https://www.facebook.com/"
    elif "tiktok" in host or "tiktokcdn" in host:
        h["Referer"] = "https://www.tiktok.com/"
    elif "twimg" in host:
        h["Referer"] = "https://twitter.com/"
    elif "pinimg" in host:
        h["Referer"] = "https://www.pinterest.com/"
    elif "dailymotion" in host:
        h["Referer"] = "https://www.dailymotion.com/"
    elif "vimeo" in host or "vimeocdn" in host:
        h["Referer"] = "https://vimeo.com/"
    return h


def direct_download(url, token, on_progress):
    """সরাসরি লিঙ্ক থেকে ফাইল ডাউনলোড (yt-dlp ছাড়া)।"""
    ext = ext_of(url) or "mp4"
    path = os.path.join(DL_DIR, f"{token}.{ext}")
    req = urllib.request.Request(url, headers=stream_headers(url))
    with urllib.request.urlopen(req, timeout=60) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        with open(path, "wb") as fh:
            while True:
                chunk = resp.read(STREAM_CHUNK)
                if not chunk:
                    break
                fh.write(chunk)
                done += len(chunk)
                if on_progress:
                    on_progress(done, total)
    return path


def run_job(job_id, url, selector):
    """একটি ডাউনলোড জব চালায় (direct হলে urllib, না হলে yt-dlp)।"""
    with JOBS_LOCK:
        job = JOBS[job_id]

    if not ensure_dl_dir():
        job["status"], job["error"] = "error", "downloads ফোল্ডার তৈরি করা যায়নি"
        return

    # --- সরাসরি লিঙ্ক (ফলব্যাক) ---
    if selector == "direct" or is_direct_media(url):
        def on_progress(done, total):
            job["bytes"] = done
            if total:
                job["percent"] = min(98, int(done * 100 / total))
        try:
            path = direct_download(url, job_id, on_progress)
        except Exception as exc:
            job["status"], job["error"] = "error", clean_err(exc)
            return
        job["file"] = path
        job["percent"], job["status"] = 100, "done"
        return

    # --- yt-dlp ---
    parts = {}

    def progress_hook(d):
        if d.get("status") != "downloading":
            return
        parts[d.get("filename")] = (
            d.get("downloaded_bytes") or 0,
            d.get("total_bytes") or d.get("total_bytes_estimate") or 0,
        )
        done = sum(v[0] for v in parts.values())
        total = sum(v[1] for v in parts.values())
        if total:
            requested = (d.get("info_dict") or {}).get("requested_formats") or []
            total = total * (len(requested) or 1) / max(len(parts), 1)
            job["percent"] = max(job["percent"], min(98, int(done * 100 / total)))

    def post_hook(d):
        if d.get("status") == "started":
            job["status"], job["percent"] = "merging", 99

    extra = {
        "outtmpl": os.path.join(DL_DIR, f"{job_id}.%(ext)s"),
        "progress_hooks": [progress_hook],
        "postprocessor_hooks": [post_hook],
        "merge_output_format": "mp4",
    }

    last_error = None
    for opts in attempt_opts(url, selector, for_download=True, **extra):
        parts.clear()
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
            last_error = None
            break
        except Exception as exc:
            last_error = exc
            print(f"[Download] client={_client_label(opts)} -> {clean_err(exc)}",
                  flush=True)

    if last_error:
        job["status"], job["error"] = "error", clean_err(last_error)
        return

    path = _picked_file(job_id)
    if not path:
        job["status"], job["error"] = "error", "ফাইল তৈরি হয়নি"
        return

    job["file"] = path
    job["percent"], job["status"] = 100, "done"


@app.post("/api/prepare")
def prepare():
    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()
    selector = payload.get("selector") or "best"

    if not url:
        return jsonify(error="URL পাওয়া যায়নি"), 400

    cleanup_old_files()
    job_id = uuid.uuid4().hex
    with JOBS_LOCK:
        JOBS[job_id] = {
            "status": "downloading", "percent": 1,
            "name": payload.get("name") or "video", "ts": time.time(),
        }
    threading.Thread(target=run_job, args=(job_id, url, selector),
                     daemon=True).start()
    return jsonify(job=job_id)


@app.get("/api/status/<job_id>")
def status(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return jsonify(status="error", error="জব পাওয়া যায়নি"), 404
    return jsonify(
        status=job["status"], percent=job["percent"],
        error=job.get("error"), bytes=job.get("bytes", 0),
        total=job.get("total", 0),
    )


@app.get("/api/file/<job_id>")
def get_file(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job or job["status"] != "done" or not job.get("file"):
        return "ফাইল প্রস্তুত নয়", 404
    if not os.path.exists(job["file"]):
        return "ফাইল আর নেই, আবার ডাউনলোড করুন", 410
    ext = os.path.splitext(job["file"])[1]
    return send_file(job["file"], as_attachment=True,
                     download_name=safe_name(job["name"]) + ext)


# ============================================================
# ১০. স্ট্রিমিং প্রক্সি (সার্ভারে কোনো ফাইল সেভ হয় না)
# ============================================================
def _stream_error(msg, code=500):
    safe = html.escape(str(msg))
    page = f"""<!doctype html><html lang="bn"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>ত্রুটি</title></head>
<body style="margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#0e0e12;color:#e4e4e7;font-family:system-ui,sans-serif;text-align:center">
<div style="padding:24px;max-width:440px">
<h1 style="font-size:1.05rem;font-weight:600">⚠️ {safe}</h1>
<p style="color:#71717a;font-size:.85rem">আবার চেষ্টা করুন অথবা অন্য কোয়ালিটি বেছে নিন।</p>
<a href="/" style="color:#818cf8">← হোমে ফিরুন</a>
</div></body></html>"""
    return page, code


def _attachment_header(name, ext):
    fname = f"{safe_name(os.path.splitext(name)[0])}.{ext}"
    ascii_name = fname.encode("ascii", "ignore").decode() or ""
    if not os.path.splitext(ascii_name)[0].strip("._-"):
        ascii_name = f"video.{ext}"
    quoted = urllib.parse.quote(fname)
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quoted}'


def _cache_get(key):
    with CACHE_LOCK:
        hit = MEDIA_CACHE.get(key)
        if hit and time.time() - hit["ts"] < MEDIA_CACHE_TTL:
            return hit["data"]
    return None


def _cache_put(key, data):
    with CACHE_LOCK:
        if len(MEDIA_CACHE) > 100:
            cutoff = time.time() - MEDIA_CACHE_TTL
            for old in [k for k, v in MEDIA_CACHE.items() if v["ts"] < cutoff]:
                MEDIA_CACHE.pop(old, None)
        MEDIA_CACHE[key] = {"ts": time.time(), "data": data}


def resolve_stream(url, selector):
    """স্ট্রিম লিঙ্ক বের করে — ধাপ: direct → yt-dlp → ফলব্যাক।"""
    key = hashlib.sha1(f"{url}|{selector}".encode("utf-8")).hexdigest()
    cached = _cache_get(key)
    if cached:
        return cached

    # ধাপ ১: সরাসরি মিডিয়া লিঙ্ক — কিছুই লাগে না
    if selector == "direct" or is_direct_media(url):
        data = {
            "mode": "single",
            "media_url": url,
            "headers": stream_headers(url),
            "ext": ext_of(url) or "mp4",
            "total": 0,
        }
        _cache_put(key, data)
        return data

    # ধাপ ২: yt-dlp
    try:
        info = first_entry(extract(url, selector, label="Resolve"))
    except Exception as exc:
        print("[Resolve] yt-dlp ব্যর্থ ->", clean_err(exc), flush=True)
        info = None

    if info:
        requested = info.get("requested_formats") or []
        if (len(requested) >= 2 and requested[0].get("url")
                and requested[1].get("url")):
            v_size = (requested[0].get("filesize")
                      or requested[0].get("filesize_approx") or 0)
            a_size = (requested[1].get("filesize")
                      or requested[1].get("filesize_approx") or 0)
            data = {
                "mode": "merge",
                "video_url": requested[0]["url"],
                "audio_url": requested[1]["url"],
                "video_headers": requested[0].get("http_headers") or {},
                "audio_headers": requested[1].get("http_headers") or {},
                "ext": "mp4",
                "total": (v_size + a_size) if (v_size and a_size) else 0,
            }
            _cache_put(key, data)
            return data
        if info.get("url"):
            size = info.get("filesize") or info.get("filesize_approx") or 0
            data = {
                "mode": "single",
                "media_url": info["url"],
                "headers": info.get("http_headers") or stream_headers(info["url"]),
                "ext": info.get("ext") or ext_of(info["url"]) or "mp4",
                "total": size,
            }
            _cache_put(key, data)
            return data

    # ধাপ ৩: ফলব্যাক (সরাসরি পেজ বিশ্লেষণ)
    result = fallback_extract(url)
    link = _pick_link((result or {}).get("links") or [], selector)
    if link:
        data = {
            "mode": "single",
            "media_url": link["url"],
            "headers": stream_headers(link["url"]),
            "ext": link["ext"] or "mp4",
            "total": link.get("size") or 0,
        }
        _cache_put(key, data)
        return data

    raise RuntimeError("স্ট্রিম লিঙ্ক পাওয়া যায়নি — ভিডিওটি প্রাইভেট বা "
                       "সীমিত হতে পারে")


@app.get("/api/resolve")
def resolve():
    url = (request.args.get("u") or "").strip()
    selector = request.args.get("sel") or "best"
    if not url or not re.match(r"^https?://", url, re.I):
        return jsonify(error="সঠিক লিঙ্ক দিন"), 400
    try:
        data = resolve_stream(url, selector)
        return jsonify(ok=True, mode=data["mode"])
    except Exception as exc:
        print("[Resolve Error]", exc, flush=True)
        return jsonify(error=clean_err(exc)), 502


def open_ffmpeg_stream(inputs, maps, kind="merge"):
    """ffmpeg দিয়ে সোর্স থেকে লাইভে stdout-এ পাঠায়।"""
    if not HAS_FFMPEG:
        raise RuntimeError("এই কোয়ালিটি স্ট্রিম করতে ffmpeg লাগবে")

    def hdr_lines(h):
        return "".join(f"{k}: {v}\r\n" for k, v in (h or {}).items())

    cmd = [shutil.which("ffmpeg") or "ffmpeg",
           "-y", "-hide_banner", "-loglevel", "error", "-nostdin"]
    for media_url, headers in inputs:
        merged = dict(headers or {})
        if not any(k.lower() == "user-agent" for k in merged):
            merged["User-Agent"] = BROWSER_UA
        if merged:
            cmd += ["-headers", hdr_lines(merged)]
        cmd += ["-i", media_url]

    if kind == "mp3":
        cmd += ["-vn", "-c:a", "libmp3lame", "-q:a", "4", "-f", "mp3", "pipe:1"]
    else:
        if maps:
            for m in maps:
                cmd += ["-map", m]
        # HLS থেকে আসা AAC (ADTS) সরাসরি MP4-তে যায় না — কনভার্ট বার্নার লাগে
        if any(re.search(r"\.m3u8(\?|$)", u, re.I) for u, _h in inputs):
            cmd += ["-bsf:a", "aac_adtstoasc"]
        cmd += ["-c", "copy",
                "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
                "-f", "mp4", "pipe:1"]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def _kill_proc(proc):
    try:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass


@app.get("/api/stream")
def stream_media():
    """mode=dl → ডাউনলোড (attachment) · mode=see → নতুন ট্যাবে প্লে (inline)।"""
    url = (request.args.get("u") or "").strip()
    selector = request.args.get("sel") or "best"
    mode = "see" if request.args.get("mode") == "see" else "dl"
    conv = request.args.get("conv") or ""
    name = request.args.get("n") or "video.mp4"
    job_id = re.sub(r"[^A-Za-z0-9_-]", "", request.args.get("job") or "")[:40] or None

    if not url or not re.match(r"^https?://", url, re.I):
        return _stream_error("সঠিক লিঙ্ক দিন", 400)

    if job_id:
        prune_jobs()
        with JOBS_LOCK:
            JOBS[job_id] = {
                "status": "streaming", "percent": 0, "bytes": 0, "total": 0,
                "name": name, "ts": time.time(),
            }

    try:
        data = resolve_stream(url, selector)
    except Exception as exc:
        print("[Stream Error]", exc, flush=True)
        _job_fail(job_id, clean_err(exc))
        return _stream_error(clean_err(exc), 502)

    if conv == "mp3":
        if data["mode"] != "single":
            return _stream_error("MP3 করার মতো অডিও লিঙ্ক পাওয়া যায়নি", 502)
        return _serve_ffmpeg(
            [(data["media_url"], data.get("headers"))], None, "audio/mpeg",
            mode, name, job_id, data.get("total") or 0, kind="mp3",
        )

    if data["mode"] == "merge":
        if mode != "see":
            return _download_and_send(url, selector, name, job_id)
        return _serve_ffmpeg(
            [(data["video_url"], data["video_headers"]),
             (data["audio_url"], data["audio_headers"])],
            ["0:v:0", "1:a:0"], "video/mp4", mode, name, job_id,
            data.get("total") or 0,
        )

    media_url = data["media_url"]
    if re.search(r"\.(m3u8|mpd)(\?|$)", media_url, re.I):
        return _serve_ffmpeg(
            [(media_url, data.get("headers"))], None, "video/mp4",
            mode, name, job_id, data.get("total") or 0,
        )
    return _serve_single(data, mode, name, job_id)


def _serve_single(data, mode, name, job_id):
    """একটি সরাসরি লিঙ্ক বাইট বাইট প্রক্সি করে পাঠায় (Range সমর্থিত)।"""
    upstream_headers = dict(data.get("headers") or {})
    client_range = request.headers.get("Range")
    if client_range:
        upstream_headers["Range"] = client_range

    req = urllib.request.Request(data["media_url"], headers=upstream_headers)
    try:
        upstream = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as exc:
        if exc.code == 416:
            return _stream_error("এই রেঞ্জে ভিডিও পাওয়া যায়নি", 416)
        return _stream_error(f"সোর্স থেকে ভিডিও আনা যায়নি (HTTP {exc.code})", 502)
    except Exception as exc:
        return _stream_error(clean_err(exc), 502)

    status_code = getattr(upstream, "status", 200) or 200
    out = {
        "Content-Type": upstream.headers.get("Content-Type") or "video/mp4",
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-store",
    }
    for header in ("Content-Length", "Content-Range"):
        value = upstream.headers.get(header)
        if value:
            out[header] = value
    if mode != "see":
        out["Content-Disposition"] = _attachment_header(name, data.get("ext") or "mp4")

    total = int(out.get("Content-Length") or 0)
    _job_set(job_id, total=total)

    if request.method == "HEAD":
        upstream.close()
        return Response(status=status_code, headers=out)

    def generate():
        done = 0
        try:
            while True:
                chunk = upstream.read(STREAM_CHUNK)
                if not chunk:
                    break
                done += len(chunk)
                if total:
                    _job_set(job_id, bytes=done,
                             percent=min(99, int(done * 100 / total)))
                else:
                    _job_set(job_id, bytes=done)
                yield chunk
            _job_set(job_id, status="done", percent=100, bytes=done)
        except GeneratorExit:
            _job_fail(job_id, "সংযোগ বিচ্ছিন্ন হয়েছে")
            raise
        except Exception as exc:
            _job_fail(job_id, clean_err(exc))
            raise
        finally:
            upstream.close()

    return Response(generate(), status=status_code, headers=out)


def _serve_ffmpeg(inputs, maps, mime, mode, name, job_id, total, kind="merge"):
    try:
        proc = open_ffmpeg_stream(inputs, maps, kind)
    except Exception as exc:
        _job_fail(job_id, clean_err(exc))
        return _stream_error(clean_err(exc), 500)

    err_lines = []

    def _drain():
        try:
            for line in iter(proc.stderr.readline, b""):
                err_lines.append(line)
        except OSError:
            pass

    threading.Thread(target=_drain, daemon=True).start()

    out = {"Content-Type": mime or "video/mp4", "Cache-Control": "no-store"}
    if mode != "see":
        out["Content-Disposition"] = _attachment_header(
            name, "mp3" if kind == "mp3" else "mp4")

    if request.method == "HEAD":
        _kill_proc(proc)
        return Response(status=200, headers=out)

    def generate():
        done = 0
        try:
            while True:
                chunk = proc.stdout.read(STREAM_CHUNK)
                if not chunk:
                    break
                done += len(chunk)
                if total:
                    _job_set(job_id, bytes=done,
                             percent=min(99, int(done * 100 / total)))
                else:
                    _job_set(job_id, bytes=done)
                yield chunk
            proc.stdout.close()
            try:
                rc = proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = -1
            if rc != 0:
                detail = b"".join(err_lines).decode("utf-8", "replace").strip()
                raise RuntimeError(detail[-300:] or f"স্ট্রিম ব্যর্থ হয়েছে (ffmpeg {rc})")
            _job_set(job_id, status="done", percent=100, bytes=done)
        except GeneratorExit:
            _kill_proc(proc)
            _job_fail(job_id, "সংযোগ বিচ্ছিন্ন হয়েছে")
            raise
        except Exception as exc:
            _kill_proc(proc)
            _job_fail(job_id, clean_err(exc))
            raise
        finally:
            _kill_proc(proc)

    return Response(generate(), status=200, headers=out)


def _download_and_send(url, selector, name, job_id):
    """মার্জ কোয়ালিটির ডাউনলোড — yt-dlp দিয়ে সার্ভারে জোড়া করে পাঠায়।"""
    if not ensure_dl_dir():
        return _stream_error("downloads ফোল্ডার তৈরি করা যায়নি", 500)

    token = job_id or uuid.uuid4().hex[:16]
    parts = {}

    def hook(d):
        if d.get("status") != "downloading":
            return
        parts[d.get("filename")] = (
            d.get("downloaded_bytes") or 0,
            d.get("total_bytes") or d.get("total_bytes_estimate") or 0,
        )
        done = sum(v[0] for v in parts.values())
        total = sum(v[1] for v in parts.values())
        _job_set(job_id, bytes=done, total=total,
                 percent=min(98, int(done * 100 / total)) if total else 0)

    extra = {
        "outtmpl": os.path.join(DL_DIR, f"{token}.%(ext)s"),
        "progress_hooks": [hook],
        "merge_output_format": "mp4",
    }

    last_error = None
    for opts in attempt_opts(url, selector, for_download=True, **extra):
        parts.clear()
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
            last_error = None
            break
        except Exception as exc:
            last_error = exc
            print(f"[MergeDL] client={_client_label(opts)} -> {clean_err(exc)}",
                  flush=True)

    if last_error:
        _job_fail(job_id, clean_err(last_error))
        return _stream_error(clean_err(last_error), 502)

    path = _picked_file(token)
    if not path:
        _job_fail(job_id, "ফাইল তৈরি হয়নি")
        return _stream_error("ফাইল তৈরি হয়নি", 502)

    size = os.path.getsize(path)
    _job_set(job_id, bytes=size, total=size, percent=99)

    headers = {
        "Content-Type": "video/mp4",
        "Content-Length": str(size),
        "Cache-Control": "no-store",
        "Content-Disposition": _attachment_header(name, "mp4"),
    }

    def generate():
        try:
            with open(path, "rb") as fh:
                while True:
                    chunk = fh.read(STREAM_CHUNK)
                    if not chunk:
                        break
                    yield chunk
            _job_set(job_id, status="done", percent=100, bytes=size)
        except GeneratorExit:
            _job_fail(job_id, "সংযোগ বিচ্ছিন্ন হয়েছে")
            raise
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    return Response(generate(), status=200, headers=headers)


# ============================================================
# ১১. মূল
# ============================================================
def print_banner(port):
    print("=" * 45)
    print("  Personal Downloader — SAJID AHMED")
    print("=" * 45)
    print(f"  🌐 Browser এ খুলুন:  http://localhost:{port}")
    print(f"  📱 ফোনে:             http://<PC-IP>:{port}")
    print("-" * 45)
    print(f"  yt-dlp : {yt_dlp.version.__version__}")
    print(f"  cookies: {'হ্যাঁ' if COOKIES else 'না (bot-check ঝুঁকি আছে)'}")
    print(f"  node   : {shutil.which('node') or 'নেই'}")
    print(f"  deno   : {shutil.which('deno') or 'নেই'}")
    if HAS_FFMPEG:
        print("  ffmpeg : পাওয়া গেছে (HD মার্জ চালু)")
    else:
        print("  ffmpeg : নেই (শুধু অডিও+ভিডিও একসাথে থাকা কোয়ালিটি দেখাবে)")
    print("  ফলব্যাক: yt-dlp ছাড়াও পেজ থেকে ভিডিও লিঙ্ক তোলা চালু")
    print("=" * 45, flush=True)


if __name__ == "__main__":
    port = find_free_port(PORT)
    if port != PORT:
        print(f"⚠️  Port {PORT} ব্লকড, তাই {port} ব্যবহার করা হচ্ছে")
    print_banner(port)
    app.run(host="0.0.0.0", port=port, threaded=True)
