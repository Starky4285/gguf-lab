/* Paper Trader service worker: network first (always the newest data), last copy when offline. */
const CACHE = 'pt-v2';
const SHELL = ['./', 'index.html', 'style.css', 'app.js', 'manifest.webmanifest', 'icons/icon-192.png', 'icons/icon-512.png'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin || url.pathname.includes('/data/reports/')) return;
  const key = url.origin + url.pathname;
  e.respondWith((async () => {
    try {
      const res = await fetch(url.href, { cache: 'no-cache' });
      if (res.ok) {
        const copy = res.clone();
        caches.open(CACHE).then(c => c.put(key, copy)).catch(() => {});
      }
      return res;
    } catch (err) {
      const hit = (await caches.match(key)) || (e.request.mode === 'navigate' ? await caches.match(new URL('./', location).href) : null);
      if (hit) return hit;
      throw err;
    }
  })());
});
