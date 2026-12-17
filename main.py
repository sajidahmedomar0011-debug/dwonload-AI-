"""
Personal Downloader - Server
By SAJID AHMED

Python + Flask + yt-dlp দিয়ে তৈরি।
YouTube, Instagram, Facebook, TikTok, X(Twitter), Pinterest সহ
সব বড় social media প্ল্যাটফর্মের ভিডিও ডাউনলোড করা যায়।
কোনো API key লাগে না।

শুরু করতে:  python main.py
"""

import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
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
from flask import Flask, jsonify, request, send_file, send_from_directory

# ============================================================
# কনফিগারেশন
# ============================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# সাময়িক ফাইল রাখার জায়গা — উইন্ডোজের লুকানো temp ফোল্ডার।
# অ্যাপ ফোল্ডারে কোনো downloads ফোল্ডার তৈরি হয় না, তাই ব্যবহারকারী
# ফোল্ডার মুছে ফেললেও সার্ভার ক্র্যাশ করে না।
DL_DIR = os.path.join(tempfile.gettempdir(), "personal-downloader")
COOKIES = os.path.join(BASE_DIR, "cookies.txt")  # প্রাইভেট/লগইন পোস্টের জন্য (ঐচ্ছিক)
INDEX_FILE = "index.html"
PORT = int(os.environ.get("PORT", 3000))
FILE_TTL = 3600  # ডাউনলোড করা ফাইল কতক্ষণ থাকবে (সেকেন্ড)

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
        with yt_dlp.YoutubeDL({**base_opts(), "skip_download": True}) as ydl:
            info = ydl.extract_info(url, download=False)

        # প্লেলিস্ট হলে প্রথম ভিডিও নেয়
        if info.get("entries"):
            info = next((e for e in info["entries"] if e), None)
        if not info:
            return jsonify(error="কোনো ভিডিও পাওয়া যায়নি"), 404

        fmts = info.get("formats") or []
        has_video = lambda f: f.get("vcodec") not in (None, "none")
        has_audio = lambda f: f.get("acodec") not in (None, "none")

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
            })

        if not medias:
            medias.append({
                "url": url, "quality": "Best",
                "extension": "mp4", "selector": "best",
            })

        if any(has_audio(f) for f in fmts):
            medias.append({
                "url": url, "quality": "Audio", "extension": "m4a",
                "selector": "bestaudio[ext=m4a]/bestaudio/best",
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
    প্রথমে ব্যবহারকারীর বাছাই কোয়ালিটি, তারপর জেনেরিক,
    তারপর ইউটিউবের অন্য ক্লায়েন্ট।
    """
    generic = "bestvideo*+bestaudio/best" if HAS_FFMPEG else "best"
    attempts = [(None, selector), (None, generic)]

    if "youtu" in url:
        for client in (["tv", "web_safari"], ["android_vr"], ["ios"], ["mweb"]):
            attempts.append((client, generic))
    return attempts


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
