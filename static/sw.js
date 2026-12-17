const CACHE_NAME = 'agent-bridge-shell-v7.19';
const PRECACHE_URLS = [
  '/',
  '/static/manifest.json',
  '/static/icon.svg',
  '/static/marked.min.js',
  '/static/fonts/PlusJakartaSans-latin.woff2',
  '/static/fonts/JetBrainsMono-latin.woff2',
  '/static/brands/antigravity.svg?v=7.19',
  '/static/brands/codex.png?v=7.19',
  '/static/brands/workbuddy.svg?v=7.19',
  '/static/app/ui.css?v=7.19',
  '/static/app/theme.css?v=7.19',
  '/static/app/idb.js?v=7.19',
  '/static/app/ui.js?v=7.19',
  '/static/app/cards.js?v=7.19',
  '/static/app/webhooks.js?v=7.19',
  '/static/app/mounts.js?v=7.19',
  '/static/app/updater.js?v=7.19',
  '/static/app/uploads.js?v=7.19',
  '/static/app/main.js?v=7.19',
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

function networkWithCacheFallback(req, timeoutMs) {
  const netPromise = fetch(req).then((resp) => {
    if (resp && resp.ok) {
      const clone = resp.clone();
      caches.open(CACHE_NAME).then((c) => c.put(req, clone)).catch(() => {});
    }
    return resp;
  });
  return Promise.race([
    netPromise,
    new Promise((_, reject) => setTimeout(() => reject(new Error('sw-timeout')), timeoutMs)),
  ]).catch(() =>
    caches.match(req).then((cached) => cached || netPromise).catch(() => caches.match('/'))
  );
}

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

  // Immutable fonts & versioned static assets (?v=...): Cache-First for instant cold/warm paint
  const isImmutableAsset =
    url.pathname.startsWith('/static/fonts/') ||
    url.pathname === '/static/marked.min.js' ||
    (url.pathname.startsWith('/static/') && url.searchParams.has('v'));
  if (isImmutableAsset) {
    event.respondWith(
      caches.match(req).then((cached) => cached || fetch(req).then((resp) => {
        if (resp && resp.ok) {
          const clone = resp.clone();
          caches.open(CACHE_NAME).then((c) => c.put(req, clone)).catch(() => {});
        }
        return resp;
      }))
    );
    return;
  }

  // App shell HTML & remaining static files: fast race with short 450ms cutoff so weak networks never white-screen
  if (url.pathname === '/' || url.pathname === '/index.html' || url.pathname.startsWith('/static/')) {
    event.respondWith(networkWithCacheFallback(req, 450));
  }
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const d = (event.notification && event.notification.data) || {};
  const hash = (d.agent && d.sessionId) ? `#${d.agent}/${encodeURIComponent(d.sessionId)}` : '/';
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientsList) => {
      for (const client of clientsList) {
        if ('focus' in client) {
          client.focus();
          if (hash !== '/' && client.navigate) client.navigate(hash).catch(() => {});
          return;
        }
      }
      if (self.clients.openWindow) return self.clients.openWindow(hash);
    })
  );
});
