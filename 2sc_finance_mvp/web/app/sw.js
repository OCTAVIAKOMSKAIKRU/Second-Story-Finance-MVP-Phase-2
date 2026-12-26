/* Second Story Finance, phone web app: opens with no signal (Phase 3).
   Keeps only the app's own files, never an API answer: no money data is cached here. Network first, so a new version
   arrives as soon as there is signal (the server revalidates each file, so an unchanged one costs a 304). */
'use strict';
const CACHE = 'ssf-app-v1';
const FILES = ['./', 'app.js', 'app.css', 'tokens.css', 'logo.svg'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(FILES)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  const mine = e.request.method === 'GET' && url.origin === location.origin && url.pathname.startsWith('/app/');
  if (!mine) return;                               // the API (/api/v1) and everything else go straight to the network
  e.respondWith(fetch(e.request).then(res => {
    if (res.ok) { const copy = res.clone(); caches.open(CACHE).then(c => c.put(e.request, copy)); }
    return res;
  }).catch(() => caches.match(e.request, { ignoreSearch: true })
    .then(hit => hit || (e.request.mode === 'navigate' ? caches.match('./') : Response.error()))));
});
