/* ============================================================
   PWA Service Worker — Personal Downloader
   শুধু app shell (HTML/manifest/icon) cache করে।
   API কখনো cache করে না (ভিডিও লিঙ্ক সবসময় সার্ভার থেকে আসবে)।
   ============================================================ */
const CACHE = 'pd-shell-v1';
const SHELL = ['/', '/manifest.json', '/icon-192.png', '/icon-512.png'];

self.addEventListener('install', (e) => {
  e.waitUntil(
    caches.open(CACHE)
      .then((c) => c.addAll(SHELL))
      .then(() => self.skipWaiting())
      .catch(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  // API ও ক্রস-অরিজিন (fonts, cdn) — সবসময় নেটওয়ার্ক (ডিফল্ট ব্রাউজার আচরণ)
  if (url.pathname.startsWith('/api/') || url.origin !== self.location.origin) return;

  // নেভিগেশন → network-first, অফলাইনে হলে cached shell
  if (req.mode === 'navigate') {
    e.respondWith(
      fetch(req)
        .then((r) => {
          if (r && r.ok) {
            const copy = r.clone();
            caches.open(CACHE).then((c) => c.put('/', copy));
          }
          return r;
        })
        .catch(() => caches.match('/'))
    );
    return;
  }

  // স্ট্যাটিক ফাইল → stale-while-revalidate (আগে cache, পেছনে আপডেট)
  e.respondWith(
    caches.match(req).then((cached) => {
      const network = fetch(req)
        .then((r) => {
          if (r && r.ok) {
            const copy = r.clone();
            caches.open(CACHE).then((c) => c.put(req, copy));
          }
          return r;
        })
        .catch(() => cached);
      return cached || network;
    })
  );
});
