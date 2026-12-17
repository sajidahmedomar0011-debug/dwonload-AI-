# 📥 Personal Downloader

**By SAJID AHMED**

Python + Flask + yt-dlp দিয়ে তৈরি একটি ভিডিও ডাউনলোডার।
YouTube, Instagram, Facebook, TikTok, X (Twitter), Pinterest সহ প্রায় সব বড়
সোশ্যাল মিডিয়া প্ল্যাটফর্ম সাপোর্ট করে। **কোনো API key লাগে না।**

---

## ✨ ফিচার

- 🎨 BLACK theme + 3D glassmorphism ডিজাইন
- ⬇️ এক ক্লিকে ডিফল্ট Downloads ফোল্ডারে অটো সেভ
- 📊 লাইভ প্রগ্রেস বার (1% → 100%)
- 🖼️ থাম্বনেইল + সব কোয়ালিটির তালিকা (4K → 144p + Audio)
- 🎬 HD/4K ভিডিও + অডিও জোড়া (ffmpeg থাকলে)
- 📱 মোবাইল ও ডেস্কটপ দুটোতেই কাজ করে
- 🔗 সার্ভারে ফাইল সাময়িকভাবে রাখে, ১ ঘণ্টা পর নিজেই মুছে যায়

---

## 🚀 লোকালি চালানো

```
run.bat এ ডাবল ক্লিক
```

অথবা টার্মিনালে:

```bash
pip install -r requirements.txt
python main.py
```

তারপর টার্মিনালে যে `http://localhost:XXXX` লিঙ্ক দেখাবে সেটা ব্রাউজারে খুলুন।

ফোন থেকে খুলতে: একই WiFi তে `http://<PC-IP>:XXXX`

---

## ☁️ GitHub + Render-এ Host করা

> ⚠️ **GitHub Pages চলবে না** — সেটা শুধু HTML রাখে। Python app-এর জন্য
> Render / Railway / PythonAnywhere লাগবে।

### ধাপ ১ — GitHub-এ push

```bash
cd downloader-new
git init
git add .
git commit -m "Personal Downloader"
git remote add origin https://github.com/<তোমার-ইউজারনেম>/personal-downloader.git
git push -u origin main
```

### ধাপ ২ — Render-এ deploy

1. [render.com](https://render.com) এ যান → **New** → **Blueprint**
2. তোমার GitHub repo সিলেক্ট করুন
3. `render.yaml` ফাইলটা পড়ে নিবে, কোনো কিছু বদলাতে হবে না
4. **Apply** চাপুন — বিল্ড + deploy নিজেই হবে
5. শেষে যে `https://xxx.onrender.com` লিঙ্ক পাবেন, সেটাই তোমার অ্যাপ

> ফ্রি টিয়ারে কিছুক্ষণ অলস থাকলে পরে নিজেই জাগে। প্রথমবার খুলতে ১-২ মিনিট লাগতে পারে।

---

## ⬇️ ফাইল কোথায় সেভ হয়

DOWNLOAD চাপলেই ফাইল তোমার **ব্রাউজারের ডিফল্ট Downloads ফোল্ডারে**
অটো সেভ হয়। ফোল্ডার বদলাতে চাইলে ব্রাউজার সেটিংস থেকে
Download location পরিবর্তন করলেই হবে।

---

## ⚠️ জরুরি টিপস

- **HD (1080p+) ভিডিওর জন্য ffmpeg লাগে।**
  Windows এ: `winget install ffmpeg`
  Linux (Render): `apt-get install ffmpeg` — `render.yaml` এ স্বয়ংক্রিয়ভাবে ইনস্টল হয়।
- সাইট হঠাৎ কাজ না করলে: `pip install -U "yt-dlp[default]"`
- **প্রাইভেট/লগইন লাগা পোস্টের জন্য** ব্রাউজার থেকে `cookies.txt` এক্সপোর্ট করে
  প্রজেক্ট ফোল্ডারে রাখুন। (এটা `.gitignore` এ আছে, commit হবে না।)

---

## 🔍 ট্রাবলশুটিং

| সমস্যা | সমাধান |
|---|---|
| `Requested format is not available` | Node.js/Deno ইনস্টল করুন, তারপর `pip install -U "yt-dlp[default]"` |
| Instagram এরর দেচ্ছে | অনেক পোস্টে `cookies.txt` লাগে |
| হোস্ট করা অ্যাপ ধীর | ফ্রি টিয়ার ঘুমিয়ে থাকে, একবার খুললেই জাগে |

---

## 🛠️ ফাইল

| ফাইল | কাজ |
|---|---|
| `main.py` | Flask সার্ভার + yt-dlp লজিক |
| `index.html` | ইউজার ইন্টারফেস ও ডিজাইন |
| `requirements.txt` | Python ডিপেন্ডেন্সি |
| `run.bat` | উইন্ডোজে এক ক্লিকে চালানো |
| `render.yaml` | Render-এ অটো deploy কনফিগ |
| `.gitignore` | অপ্রয়োজনীয় ফাইল বাদ রাখে |

---

© 2026 Copyrights law. All Rights Reserved.
Build for personal use.
