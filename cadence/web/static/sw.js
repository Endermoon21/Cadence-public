// Minimal service worker: caches the static shell (CSS, JS, icons) so the PWA installs and the chrome paints
// instantly. Pages themselves always come from the network; ledger data is never cached.
const CACHE = 'cadence-shell-v2';
const SHELL = ['/static/tokens.css', '/static/app.css', '/static/pond-engine.js', '/static/pond.js', '/static/ux.js', '/static/qol.js', '/offline', '/static/htmx.min.js', '/static/icon.svg'];
self.addEventListener('install', (e) => { e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL))); self.skipWaiting(); });
self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k)))));
  self.clients.claim();
});
self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin) return;
  // a page that cannot be reached shows the cached "out of reach" page instead of the browser's error
  if (e.request.mode === 'navigate') { e.respondWith(fetch(e.request).catch(() => caches.match('/offline'))); return; }
  if (!url.pathname.startsWith('/static/')) return;
  e.respondWith(caches.match(e.request).then((hit) => {
    const net = fetch(e.request).then((r) => { caches.open(CACHE).then((c) => c.put(e.request, r.clone())); return r; });
    return hit || net;
  }));
});
