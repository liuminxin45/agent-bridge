const CACHE_NAME = 'agent-bridge-shell-v5.8';
const PRECACHE_URLS = [
  '/',
  '/static/manifest.json',
  '/static/icon.svg',
  '/static/marked.min.js',
  '/static/fonts/PlusJakartaSans-latin.woff2',
  '/static/fonts/JetBrainsMono-latin.woff2',
  '/static/brands/antigravity.svg?v=5.8',
  '/static/brands/codex.png?v=5.8',
  '/static/brands/workbuddy.svg?v=5.8',
  '/static/app/ui.css?v=5.8',
  '/static/app/theme.css?v=5.8',
  '/static/app/idb.js?v=5.8',
  '/static/app/ui.js?v=5.8',
  '/static/app/cards.js?v=5.8',
  '/static/app/webhooks.js?v=5.8',
  '/static/app/mounts.js?v=5.8',
  '/static/app/updater.js?v=5.8',
  '/static/app/main.js?v=5.8',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(PRECACHE_URLS)).catch(() => {})
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // Never intercept API calls, SSE streams, or reverse-proxied web mounts
  if (
    url.pathname.startsWith('/api/') ||
    url.pathname.startsWith('/p/') ||
    url.pathname.startsWith('/n/') ||
    (req.headers.get('accept') || '').includes('text/event-stream')
  ) {
    return;
  }

  // Fonts are immutable: cache-first
  if (url.pathname.startsWith('/static/fonts/')) {
    event.respondWith(
      caches.match(req).then((cached) => cached || fetch(req).then((resp) => {
        if (resp && resp.ok) {
          const clone = resp.clone();
          caches.open(CACHE_NAME).then((c) => c.put(req, clone));
        }
        return resp;
      }))
    );
    return;
  }

  // App shell HTML & static assets: network-first with short timeout fallback to cache
  if (url.pathname === '/' || url.pathname === '/index.html' || url.pathname.startsWith('/static/')) {
    event.respondWith(
      Promise.race([
        fetch(req).then((resp) => {
          if (resp && resp.ok) {
            const clone = resp.clone();
            caches.open(CACHE_NAME).then((c) => c.put(req, clone));
          }
          return resp;
        }),
        new Promise((_, reject) => setTimeout(() => reject(new Error('sw-timeout')), 2500)),
      ]).catch(() =>
        caches.match(req)
          .then((cached) => cached || caches.match('/'))
      )
    );
  }
});
