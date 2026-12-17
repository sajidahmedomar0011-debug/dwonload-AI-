"""
Personal Downloader - Server
By SAJID AHMED

Python + Flask + yt-dlp দিয়ে তৈরি।
YouTube, Instagram, Facebook, TikTok, X(Twitter), Pinterest সহ
সব বড় social media প্ল্যাটফর্মের ভিডিও ডাউনলোড করা যায়।
কোনো API key লাগে না।

শুরু করতে:  python main.py
"""

import hashlib
import html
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

# Windows terminal অনেক সময় cp1252 ব্যবহার করে, তাই শুরুতেই UTF-8 ঠিক করে দিই
# না হলে বাংলা ও emoji প্রিন্ট করতে UnicodeEncodeError আসে
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import yt_dlp
from flask import Flask, Response, jsonify, request, send_file, send_from_directory

# ============================================================
# কনফিগারেশন
# ============================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# সাময়িক ফাইল রাখার জায়গা — উইন্ডোজের লুকানো temp ফোল্ডার।
# অ্যাপ ফোল্ডারে কোনো downloads ফোল্ডার তৈরি হয় না, তাই ব্যবহারকারী
# ফোল্ডার মুছে ফেললেও সার্ভার ক্র্যাশ করে না।
DL_DIR = os.path.join(tempfile.gettempdir(), "personal-downloader")
COOKIES = os.path.join(BASE_DIR, "cookies.txt")  # প্রাইভেট/লগইন পোস্টের জন্য (ঐচ্ছিক)

# YouTube bot-check bypass — cookies GitHub-এ কমিট হবে না,
# Render Dashboard-এর env (YT_COOKIES_B64) থেকে base64 ডিকোড করে লোড হয়।
_ck_b64 = os.environ.get("YT_COOKIES_B64", "").strip()
if _ck_b64:
    try:
        import base64 as _b64mod
        with open(COOKIES, "wb") as _ckf:
            _ckf.write(_b64mod.b64decode(_ck_b64))
        print("✅ YouTube cookies লোড হয়েছে (env)")
    except Exception as _cke:
        print("⚠️ cookies লোড ব্যর্থ:", _cke)
INDEX_FILE = "index.html"
PORT = int(os.environ.get("PORT", 3000))
FILE_TTL = 3600  # ডাউনলোড করা ফাইল কতক্ষণ থাকবে (সেকেন্ড)

# স্ট্রিমিং (no storage) — resolve করা সোর্স লিঙ্ক সাময়িকভাবে cache-এ রাখা হয়,
# যাতে SEE/DOWNLOAD চাপার সময় বারবার yt-dlp না চালাতে হয়।
MEDIA_CACHE = {}             # { sha1_key: {"ts": float, "data": dict} }
MEDIA_CACHE_TTL = 600        # ১০ মিনিট (CDN লিঙ্ক সাধারণত কয়েক ঘণ্টা চলে)
STREAM_CHUNK = 256 * 1024    # একসাথে কত বাইট ইউজারের কাছে পাঠানো হবে

HAS_FFMPEG = shutil.which("ffmpeg") is not None

app = Flask(__name__)
JOBS = {}   # { job_id: {...} }
JOBS_LOCK = threading.Lock()


# ============================================================
# সাহায্যকারী ফাংশন
# ============================================================
def clean_err(exc):
    """yt-dlp বা অন্য এরর থেকে পরিষ্কার, পাঠযোগ্য মেসেজ বানায়।"""
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(exc)).strip().splitlines()
    msg = text[-1] if text else "অজানা সমস্যা হয়েছে"

    if "not available" in msg and "youtube" in msg.lower():
        return (
            "ইউটিউব ফরম্যাট পাওয়া যাচ্ছে না। টার্মিনালে "
            "'pip install -U \"yt-dlp[default]\"' চালান এবং Node.js/Deno "
            "ইনস্টল আছে কিনা দেখুন"
        )
    return msg[:220]


def base_opts():
    """yt-dlp-র সাধারণ অপশন সেট করে।"""
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 30,
    }
    # JS runtimes (Node/Deno) only if available - optional for most sites
    import shutil
    if shutil.which("node") or shutil.which("deno"):
        opts["js_runtimes"] = {"deno": {}, "node": {}}
        opts["remote_components"] = ["ejs:github"]
    if os.path.exists(COOKIES):
        opts["cookiefile"] = COOKIES
    return opts


def safe_name(text, fallback="video"):
    """ফাইলনামে ব্যবহারযোগ্য নিরাপদ নাম তৈরি করে।"""
    text = re.sub(r"[^\w\u0980-\u09FF\- ]+", "", text or "").strip()
    text = re.sub(r"\s+", "_", text)[:50]
    return text or fallback


def find_free_port(preferred):
    """পছন্দের পোর্ট ব্যর্থ হলে বিকল্পগুলো মধ্যে ফাঁকা পোর্ট খোঁজে।"""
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
# সার্ভার রুট
# ============================================================
@app.get("/")
def home():
    return send_from_directory(BASE_DIR, INDEX_FILE)


@app.get("/favicon.ico")
def favicon():
    return "", 204


# ---------- PWA: manifest, service worker, আইকন ----------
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
    """সার্ভার ও ডিপেন্ডেন্সির অবস্থা দেখায়।"""
    return jsonify(
        ok=True,
        ffmpeg=HAS_FFMPEG,
        yt_dlp=yt_dlp.version.__version__,
        node=bool(shutil.which("node")),
        deno=bool(shutil.which("deno")),
        cookies=os.path.exists(COOKIES),
    )


# ============================================================
# ১. লিঙ্ক বিশ্লেষণ → কোয়ালিটির তালিকা
# ============================================================
@app.post("/api/fetch-video")
def fetch_video():
    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()

    if not url:
        return jsonify(error="URL প্রদান করুন!"), 400
    if not re.match(r"^https?://", url, re.I):
        return jsonify(error="সঠিক লিংক দিন (http/https দিয়ে শুরু হতে হবে)"), 400

    try:
        # একাধিক client দিয়ে চেষ্টা — YouTube bot-check এলে পরেরটা চালু হয়
        info, last_err = None, None
        for client, fmt in build_attempts(url, "best"):
            opts = {**base_opts(), "skip_download": True, "format": fmt}
            if client:
                opts["extractor_args"] = {"youtube": {"player_client": client}}
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                last_err = None
                break
            except Exception as exc:
                last_err = exc
                print(f"[Fetch] client={client} -> {clean_err(exc)}", flush=True)
        if info is None:
            return jsonify(error=clean_err(last_err) if last_err else "লিঙ্ক পড়া যায়নি"), 502

        # প্লেলিস্ট হলে প্রথম ভিডিও নেয়
        if info.get("entries"):
            info = next((e for e in info["entries"] if e), None)
        if not info:
            return jsonify(error="কোনো ভিডিও পাওয়া যায়নি"), 404

        fmts = info.get("formats") or []
        has_video = lambda f: f.get("vcodec") not in (None, "none")
        has_audio = lambda f: f.get("acodec") not in (None, "none")
        fsize = lambda f: f.get("filesize") or f.get("filesize_approx") or 0

        # প্রতিটি কোয়ালিটির আনুমানিক সাইজ — ডাউনলোডের আগেই ইউজার দেখতে পায়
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

        # ffmpeg না থাকলে শুধু অডিও-সহ ফরম্যাটই দেখাবে
        if HAS_FFMPEG:
            heights = {f["height"] for f in fmts if f.get("height") and has_video(f)}
        else:
            heights = {
                f["height"] for f in fmts
                if f.get("height") and has_video(f) and has_audio(f)
            }

        medias = []
        for h in sorted(heights, reverse=True):
            if HAS_FFMPEG:
                selector = (
                    f"bestvideo[height={h}]+bestaudio/best[height={h}]/"
                    f"best[height<={h}]/best"
                )
            else:
                selector = f"best[height<={h}][acodec!=none]/best[height<={h}]/best"
            medias.append({
                "url": url,
                "quality": f"{h}p",
                "extension": "mp4",
                "selector": selector,
                "size": size_for(h),
            })

        if not medias:
            medias.append({
                "url": url, "quality": "Best",
                "extension": "mp4", "selector": "best", "size": 0,
            })

        if any(has_audio(f) for f in fmts):
            medias.append({
                "url": url, "quality": "Audio", "extension": "m4a",
                "selector": "bestaudio[ext=m4a]/bestaudio/best",
                "size": best_audio,
            })
            # MP3 — সরাসরি অডিও কনভার্ট (ffmpeg পাইপে, সার্ভারে ফাইল সেভ ছাড়া)
            if HAS_FFMPEG:
                medias.append({
                    "url": url, "quality": "MP3", "extension": "mp3",
                    "selector": "bestaudio[ext=m4a]/bestaudio/best",
                    "conv": "mp3", "size": best_audio,
                })

        return jsonify(
            title=info.get("title") or "ডাউনলোড রেডি!",
            thumb=info.get("thumbnail"),
            medias=medias,
        )

    except Exception as exc:
        print("[Fetch Error]", exc)
        return jsonify(error=clean_err(exc)), 500


# ============================================================
# ২. সার্ভারে ডাউনলোড (ব্যাকগ্রাউন্ড থ্রেড) + প্রগ্রেস
# ============================================================
def ensure_dl_dir():
    """downloads ফোল্ডার আছে কিনা দেখে, না থাকলে তৈরি করে।
    ফোল্ডার মুছে গেলে বা সরানো হলে সার্ভার ক্র্যাশ না করে এটাই বাঁচায়।
    """
    try:
        os.makedirs(DL_DIR, exist_ok=True)
        return True
    except OSError as exc:
        print("[Dir Error]", exc)
        return False


def cleanup_old_files():
    """১ ঘণ্টা আগের ডাউনলোড করা ফাইল মুছে ফেলে।"""
    if not ensure_dl_dir():
        return
    now = time.time()
    try:
        names = os.listdir(DL_DIR)
    except OSError as exc:
        print("[Cleanup Error]", exc)
        return
    for name in names:
        path = os.path.join(DL_DIR, name)
        try:
            if now - os.path.getmtime(path) > FILE_TTL:
                os.remove(path)
        except OSError:
            pass


def build_attempts(url, selector):
    """একাধিক কৌশলে চেষ্টা করার তালিকা তৈরি করে।
    YouTube এখন default client-এ bot-check দেয় ("Sign in to confirm you're not a bot"
    ও "Failed to extract any player response") — তাই android_creator দিয়ে শুরু
    (কাজ করছে + পূর্ণ 1080p ফরম্যাট দেয়), তারপর default, তারপর বাকি client গুলো।
    """
    generic = "bestvideo*+bestaudio/best" if HAS_FFMPEG else "best"
    attempts = [(None, selector), (None, generic)]

    if "youtu" in url:
        yt_attempts = [
            (["android_creator"], selector),
            (["android_creator"], generic),
            (None, selector),
            (None, generic),
        ]
        for client in (["android_vr"], ["tv", "web_safari"], ["ios"], ["mweb"]):
            yt_attempts.append((client, generic))
        return yt_attempts
    return attempts


# ============================================================
# স্ট্রিমিং সাপোর্ট — সার্ভারে কোনো ফাইল সেভ ছাড়াই ইউজারের কাছে ভিডিও
# ============================================================
def _cache_put(key, data):
    """resolve করা লিঙ্ক cache-এ রাখে (১০ মিনিট)।"""
    if len(MEDIA_CACHE) > 100:
        cutoff = time.time() - MEDIA_CACHE_TTL
        for old in [k for k, v in MEDIA_CACHE.items() if v["ts"] < cutoff]:
            MEDIA_CACHE.pop(old, None)
    MEDIA_CACHE[key] = {"ts": time.time(), "data": data}


def resolve_stream(url, selector):
    """yt-dlp দিয়ে সরাসরি স্ট্রিম লিঙ্ক বের করে — ডাউনলোড কিছু হয় না।
    যদি কোয়ালিটির জন্য আলাদা ভিডিও+অডিও লাগে → mode="merge" (ffmpeg দিয়ে লাইভ জোড়া)
    না হলে একটি সরাসরি লিঙ্ক → mode="single"।
    """
    key = hashlib.sha1(f"{url}|{selector}".encode("utf-8")).hexdigest()
    hit = MEDIA_CACHE.get(key)
    if hit and time.time() - hit["ts"] < MEDIA_CACHE_TTL:
        return hit["data"]

    last_error = None
    for client, fmt in build_attempts(url, selector):
        opts = {**base_opts(), "skip_download": True, "format": fmt}
        if client:
            opts["extractor_args"] = {"youtube": {"player_client": client}}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)

            if info.get("entries"):
                info = next((e for e in info["entries"] if e), None)
            if not info:
                raise RuntimeError("কোনো ভিডিও পাওয়া যায়নি")

            requested = info.get("requested_formats") or []
            if len(requested) >= 2 and requested[0].get("url") and requested[1].get("url"):
                v_size = requested[0].get("filesize") or requested[0].get("filesize_approx") or 0
                a_size = requested[1].get("filesize") or requested[1].get("filesize_approx") or 0
                data = {
                    "mode": "merge",
                    "video_url": requested[0]["url"],
                    "audio_url": requested[1]["url"],
                    "video_headers": requested[0].get("http_headers") or {},
                    "audio_headers": requested[1].get("http_headers") or {},
                    "ext": "mp4",
                    "total": (v_size + a_size) if (v_size and a_size) else 0,
                }
            elif info.get("url"):
                size = info.get("filesize") or info.get("filesize_approx") or 0
                data = {
                    "mode": "single",
                    "media_url": info["url"],
                    "headers": info.get("http_headers") or {},
                    "ext": info.get("ext") or "mp4",
                    "total": size,
                }
            else:
                raise RuntimeError("স্ট্রিম লিঙ্ক পাওয়া যায়নি")

            _cache_put(key, data)
            return data
        except Exception as exc:
            last_error = exc
            print(f"[Resolve] client={client} format={fmt[:30]}… -> {clean_err(exc)}")

    raise last_error or RuntimeError("স্ট্রিম লিঙ্ক তৈরি করা যায়নি")


def open_ffmpeg_stream(inputs, maps, kind="merge"):
    """ffmpeg দিয়ে সোর্স থেকে লাইভে প্রসেস করে stdout এ পাঠায়।
    সার্ভারে কোনো ফাইল সেভ হয় না — পুরোটাই পাইপে স্ট্রিম হয়।
    inputs: [(url, headers_dict), ...]
    maps:   ["0:v:0", "1:a:0"] বা None (একটি সোর্স হলে)
    kind:   "merge" → ভিডিও+অডিও জোড়া (mp4), "mp3" → অডিও কনভার্ট
    """
    if not HAS_FFMPEG:
        raise RuntimeError("এই কোয়ালিটি স্ট্রিম করতে ffmpeg লাগবে")

    def hdr_lines(h):
        return "".join(f"{k}: {v}\r\n" for k, v in (h or {}).items())

    # YouTube কখনো ডিফল্ট UA দেখে 403 দেয় — সবসময় ব্রাউজার UA বসিয়ে দিই
    browser_ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

    cmd = [shutil.which("ffmpeg") or "ffmpeg",
           "-y", "-hide_banner", "-loglevel", "error", "-nostdin"]
    for media_url, headers in inputs:
        merged = dict(headers or {})
        if not any(k.lower() == "user-agent" for k in merged):
            merged["User-Agent"] = browser_ua
        if merged:
            cmd += ["-headers", hdr_lines(merged)]
        cmd += ["-i", media_url]

    if kind == "mp3":
        # শুধু অডিও তুলে MP3 এনকোড — পাইপে, কোনো টেম্প ফাইল ছাড়া
        cmd += ["-vn", "-c:a", "libmp3lame", "-q:a", "4", "-f", "mp3", "pipe:1"]
    else:
        if maps:
            for m in maps:
                cmd += ["-map", m]
        # পাইপে লেখার জন্য fragmented MP4 — ব্রাউজার সরাসরি প্লে করতে পারে
        cmd += ["-c", "copy",
                "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
                "-f", "mp4", "pipe:1"]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def _job_set(job_id, **fields):
    """stream চলাকালীন প্রগ্রেস আপডেট করে (thread-safe)।"""
    if not job_id:
        return
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job:
            job.update(fields)


def _job_fail(job_id, err):
    """বন্ধ হলে বা এরর হলে জবটি error দেখায় (done হলে আর ছুঁয় না)।"""
    if not job_id:
        return
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job and job["status"] != "done":
            job["status"], job["error"] = "error", err


def prune_jobs():
    """১ ঘণ্টা আগের stream জব মুছে ফেলে (JOBS বড় হয়ে যাওয়া ঠেকায়)।"""
    now = time.time()
    with JOBS_LOCK:
        for old in [k for k, v in JOBS.items() if now - v.get("ts", now) > FILE_TTL]:
            del JOBS[old]


def run_job(job_id, url, selector):
    """একটি ডাউনলোড জব চালায় এবং প্রগ্রেস আপডেট করে।"""
    with JOBS_LOCK:
        job = JOBS[job_id]

    if not ensure_dl_dir():
        job["status"], job["error"] = "error", "downloads ফোল্ডার তৈরি করা যায়নি"
        return

    parts = {}

    def progress_hook(d):
        if d.get("status") != "downloading":
            return
        requested = (d.get("info_dict") or {}).get("requested_formats") or []
        multiplier = len(requested) or 1
        parts[d.get("filename")] = (
            d.get("downloaded_bytes") or 0,
            d.get("total_bytes") or d.get("total_bytes_estimate") or 0,
        )
        done = sum(v[0] for v in parts.values())
        total = sum(v[1] for v in parts.values())
        if total:
            total = total * multiplier / max(len(parts), 1)
            job["percent"] = max(job["percent"], min(98, int(done * 100 / total)))

    def post_hook(d):
        if d.get("status") == "started":
            job["status"], job["percent"] = "merging", 99

    outtmpl = os.path.join(DL_DIR, f"{job_id}.%(ext)s")
    opts = {
        **base_opts(),
        "format": selector,
        "outtmpl": outtmpl,
        "progress_hooks": [progress_hook],
        "postprocessor_hooks": [post_hook],
        "merge_output_format": "mp4",
    }

    last_error = None
    try:
        for client, fmt in build_attempts(url, selector):
            attempt_opts = {**opts, "format": fmt}
            if client:
                attempt_opts["extractor_args"] = {"youtube": {"player_client": client}}

            parts.clear()
            try:
                with yt_dlp.YoutubeDL(attempt_opts) as ydl:
                    ydl.download([url])
                last_error = None
                break
            except Exception as exc:
                last_error = exc
                print(f"[Retry] client={client} format={fmt[:25]}… -> {clean_err(exc)}")

        if last_error:
            raise last_error

        files = [
            f for f in os.listdir(DL_DIR)
            if f.startswith(job_id + ".") and not f.endswith((".part", ".ytdl"))
        ]
        if not files:
            raise RuntimeError("ফাইল তৈরি হয়নি")

        biggest = max(files, key=lambda f: os.path.getsize(os.path.join(DL_DIR, f)))
        job["file"] = os.path.join(DL_DIR, biggest)
        job["percent"], job["status"] = 100, "done"

    except Exception as exc:
        print("[Download Error]", exc)
        job["status"], job["error"] = "error", clean_err(exc)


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
            "status": "downloading",
            "percent": 1,
            "name": payload.get("name") or "video",
        }

    threading.Thread(target=run_job, args=(job_id, url, selector), daemon=True).start()
    return jsonify(job=job_id)


@app.get("/api/status/<job_id>")
def status(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return jsonify(status="error", error="জব পাওয়া যায়নি"), 404
    return jsonify(
        status=job["status"],
        percent=job["percent"],
        error=job.get("error"),
        bytes=job.get("bytes", 0),
        total=job.get("total", 0),
    )


# ============================================================
# ৩. তৈরি ফাইল ব্রাউজারে পাঠানো (PC/ফোনের Downloads এ অটো সেভ)
# ============================================================
@app.get("/api/file/<job_id>")
def get_file(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)

    if not job or job["status"] != "done" or not job.get("file"):
        return "ফাইল প্রস্তুত নয়", 404
    if not os.path.exists(job["file"]):
        return "ফাইল আর নেই, আবার ডাউনলোড করুন", 410

    ext = os.path.splitext(job["file"])[1]
    download_name = safe_name(job["name"]) + ext
    return send_file(job["file"], as_attachment=True, download_name=download_name)


# ============================================================
# ৪. স্ট্রিমিং প্রক্সি — সার্ভারে কোনো ফাইল সেভ হয় না,
#    সোর্স থেকে সরাসরি ইউজারের ব্রাউজারে যায়। আসল CDN URL
#    কখনো ব্রাউজারে যায় না — সবকিছু এখান দিয়ে প্রক্সি হয়।
# ============================================================
def _stream_error(msg, code=500):
    """SEE বাটনের নতুন ট্যাবে পাঠযোগ্য ছোট এরর পেজ দেখায়।"""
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
    """Content-Disposition — বাংলা নাম থাকলে UTF-8 ফরম্যাটে (RFC 5987)।"""
    fname = f"{safe_name(os.path.splitext(name)[0])}.{ext}"
    ascii_name = fname.encode("ascii", "ignore").decode() or ""
    # পুরো নাম বাংলা/ইউনিকোড হলে ASCII ফলব্যাক ফাঁকা হয়ে যায় → "video" বসাই
    if not os.path.splitext(ascii_name)[0].strip("._-"):
        ascii_name = f"video.{ext}"
    quoted = urllib.parse.quote(fname)
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quoted}'


@app.get("/api/resolve")
def resolve():
    """ডাউনলোড শুরুর আগে স্ট্রিম লিঙ্ক যাচাই করে + cache গরম করে।"""
    url = (request.args.get("u") or "").strip()
    selector = request.args.get("sel") or "best"
    if not url or not re.match(r"^https?://", url, re.I):
        return jsonify(error="সঠিক লিংক দিন"), 400
    try:
        data = resolve_stream(url, selector)
        return jsonify(ok=True, mode=data["mode"])
    except Exception as exc:
        print("[Resolve Error]", exc)
        return jsonify(error=clean_err(exc)), 500


@app.get("/api/stream")
def stream_media():
    """মূল স্ট্রিমিং এন্ডপয়েন্ট।
    mode=dl  → ব্রাউজারের Downloads ফোল্ডারে (attachment)
    mode=see → নতুন ট্যাবে ভিডিও প্লে (inline, target=_blank দিয়ে)
    ইউজার শুধু আমাদের সার্ভারের লিঙ্ক দেখে, আসল সোর্স URL নয়।
    """
    url = (request.args.get("u") or "").strip()
    selector = request.args.get("sel") or "best"
    mode = "see" if request.args.get("mode") == "see" else "dl"
    conv = request.args.get("conv") or ""
    name = request.args.get("n") or "video.mp4"
    job_id = re.sub(r"[^A-Za-z0-9_-]", "", request.args.get("job") or "")[:40] or None

    if not url or not re.match(r"^https?://", url, re.I):
        return _stream_error("সঠিক লিংক দিন", 400)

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
        print("[Stream Error]", exc)
        _job_fail(job_id, clean_err(exc))
        return _stream_error(clean_err(exc), 502)

    if conv == "mp3":
        # অডিও সরাসরি MP3-এ কনভার্ট করে স্ট্রিম — সার্ভারে কিছু সেভ হয় না
        if data["mode"] != "single":
            return _stream_error("MP3 করার মতো অডিও লিঙ্ক পাওয়া যায়নি", 502)
        return _serve_ffmpeg(
            [(data["media_url"], data.get("headers"))], None, "audio/mpeg",
            mode, name, job_id, data.get("total") or 0, kind="mp3",
        )

    if data["mode"] == "merge":
        # আলাদা ভিডিও+অডিও লাগে (1080p+) —
        #  ডাউনলোড: yt-dlp দিয়ে সার্ভারে জোড়া করে ফাইল পাঠানো। রেন্ডার ফ্রি প্ল্যানে
        #  ffmpeg লাইভ-স্ট্রিম মার্জ যখন ব্যর্থ হয়, এ পথ সবসময় নির্ভরযোগ্যভাবে কাজ করে।
        if mode != "see":
            return _download_and_send(url, selector, name, job_id)
        # SEE (নতুন ট্যাবে প্লে): ffmpeg দিয়ে লাইভ স্ট্রিম — সার্ভারে কিছু সেভ হয় না
        return _serve_ffmpeg(
            [(data["video_url"], data["video_headers"]),
             (data["audio_url"], data["audio_headers"])],
            ["0:v:0", "1:a:0"], "video/mp4", mode, name, job_id, data.get("total") or 0,
        )

    media_url = data["media_url"]
    if re.search(r"\.(m3u8|mpd)(\?|$)", media_url, re.I):
        # HLS/DASH ম্যানিফেস্ট → ffmpeg দিয়ে লাইভ remux (কোনো ফাইল সেভ হয় না)
        return _serve_ffmpeg(
            [(media_url, data.get("headers"))], None, "video/mp4",
            mode, name, job_id, data.get("total") or 0,
        )
    return _serve_single(data, mode, name, job_id)


def _serve_single(data, mode, name, job_id):
    """একটি সরাসরি লিঙ্ক হলে বাইট বাইট প্রক্সি করে পাঠায় (Range সমর্থিত → SEEতে স্ক্রাব চলে)।"""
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

    status = getattr(upstream, "status", 200) or 200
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
        return Response(status=status, headers=out)

    def generate():
        done = 0
        try:
            while True:
                chunk = upstream.read(STREAM_CHUNK)
                if not chunk:
                    break
                done += len(chunk)
                if total:
                    _job_set(job_id, bytes=done, percent=min(99, int(done * 100 / total)))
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

    return Response(generate(), status=status, headers=out)


def _serve_ffmpeg(inputs, maps, mime, mode, name, job_id, total, kind="merge"):
    """ffmpeg পাইপ থেকে স্ট্রিম (merge / HLS / MP3) — কোনো টেম্প ফাইল লাগে না।"""
    try:
        proc = open_ffmpeg_stream(inputs, maps, kind)
    except Exception as exc:
        _job_fail(job_id, clean_err(exc))
        return _stream_error(clean_err(exc), 500)

    # stderr বাক না পড়ে যাওয়ার জন্য আলাদা থ্রেডে পড়তে থাকে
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
        out["Content-Disposition"] = _attachment_header(name, "mp3" if kind == "mp3" else "mp4")

    if request.method == "HEAD":
        proc.kill()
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
                    _job_set(job_id, bytes=done, percent=min(99, int(done * 100 / total)))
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


def _kill_proc(proc):
    try:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _download_and_send(url, selector, name, job_id):
    """মার্জ কোয়ালিটির ডাউনলোড (ভিডিও+অডিও আলাদা) — yt-dlp দিয়ে সার্ভারে জোড়া
    করে ফাইলটি ব্রাউজারে পাঠায়। ffmpeg লাইভ-স্ট্রিম মার্জ রেন্ডারে ব্যর্থ হলেও
    এ পথ নির্ভরযোগ্যভাবে কাজ করে (yt-dlp নিজেই URL/হেডার সামলায়)।
    প্রগ্রেস JOBS-এ যায় → ফ্রন্টএন্ড শতাংশ/স্পিড দেখায়।
    ফাইল পাঠানো শেষ হলেই মুছে যায় — সার্ভারে কিছু থাকে না (TTL ক্লিনআপ সুরক্ষা)।
    """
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

    opts = {
        **base_opts(),
        "format": selector,
        "outtmpl": os.path.join(DL_DIR, f"{token}.%(ext)s"),
        "progress_hooks": [hook],
        "merge_output_format": "mp4",
    }

    last_error = None
    for client, fmt in build_attempts(url, selector):
        attempt = {**opts, "format": fmt}
        if client:
            attempt["extractor_args"] = {"youtube": {"player_client": client}}
        parts.clear()
        try:
            with yt_dlp.YoutubeDL(attempt) as ydl:
                ydl.download([url])
            last_error = None
            break
        except Exception as exc:
            last_error = exc
            print(f"[MergeDL] client={client} format={fmt[:30]}… -> {clean_err(exc)}")

    if last_error:
        _job_fail(job_id, clean_err(last_error))
        return _stream_error(clean_err(last_error), 502)

    try:
        files = [f for f in os.listdir(DL_DIR)
                 if f.startswith(token + ".") and not f.endswith((".part", ".ytdl"))]
    except OSError:
        files = []
    if not files:
        _job_fail(job_id, "ফাইল তৈরি হয়নি")
        return _stream_error("ফাইল তৈরি হয়নি", 502)

    path = os.path.join(DL_DIR, max(files, key=lambda f: os.path.getsize(os.path.join(DL_DIR, f))))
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
# মূল
# ============================================================
def print_banner(port):
    print("=" * 45)
    print("  Personal Downloader — SAJID AHMED")
    print("=" * 45)
    print(f"  🌐 Browser এ খুলুন:  http://localhost:{port}")
    print(f"  📱 ফোনে:             http://<PC-IP>:{port}")
    print("-" * 45)
    print(f"  yt-dlp : {yt_dlp.version.__version__}")
    print(f"  node   : {shutil.which('node') or 'নেই'}")
    print(f"  deno   : {shutil.which('deno') or 'নেই'}")
    if HAS_FFMPEG:
        print("  ffmpeg : পাওয়া গেছে (HD মার্জ চালু)")
    else:
        print("  ffmpeg : নেই (শুধু অডিও+ভিডিও একসাথে থাকা কোয়ালিটি দেখাবে)")
    print("=" * 45)


if __name__ == "__main__":
    port = find_free_port(PORT)
    if port != PORT:
        print(f"⚠️  Port {PORT} ব্লকড, তাই {port} ব্যবহার করা হচ্ছে")
    print_banner(port)
    app.run(host="0.0.0.0", port=port, threaded=True)
