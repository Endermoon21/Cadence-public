// Minimal service worker: caches the static shell (CSS, JS, fonts, icons) so the PWA installs and the chrome paints
// instantly. Pages themselves always come from the network; ledger data is never cached. It also shows the
// "fetches finished" notifications, which Android only accepts from a service worker.
const CACHE = 'cadence-shell-v22';
const SHELL = ['/static/tokens.css', '/static/app.css', '/static/pond-engine.js', '/static/pond.js', '/static/ux.js', '/static/qol.js',
  '/static/look.js', '/static/horizon.js', '/static/fold.js', '/static/focus.js', '/static/wall.js', '/static/flaps.js', '/static/land.js', '/static/isles.js', '/static/wave.js', '/static/orbit.js', '/static/plain.js', '/static/trash.js', '/offline',
  '/static/htmx.min.js', '/static/icon.svg', '/static/logo.png', '/static/fonts/pixelify-sans-latin-wght.woff2',
  '/static/fonts/atkinson-hyperlegible-latin-400.woff2', '/static/fonts/atkinson-hyperlegible-latin-700.woff2'];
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
    const net = fetch(e.request).then((r) => {
      if (r.ok) { const copy = r.clone(); caches.open(CACHE).then((c) => c.put(e.request, copy)); }  // clone before the page reads it
      return r;
    });
    if (hit) { net.catch(() => {}); return hit; }
    // the shell is kept without its ?v=: good enough for the "out of reach" page when there is no network
    return net.catch(() => caches.match(e.request, { ignoreSearch: true }).then((old) => old || Response.error()));
  }));
});
// tapping a notification brings Cadence forward, or opens the Activity page when no window is left
self.addEventListener('notificationclick', (e) => {
  e.notification.close();
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((list) => {
    const win = list.find((c) => 'focus' in c);
    if (win) return win.focus();
    return self.clients.openWindow ? self.clients.openWindow('/activity') : undefined;
  }));
});
