const CACHE_NAME = 'agent-bridge-shell-v7.23';
const PRECACHE_URLS = [
  '/',
  '/static/manifest.json',
  '/static/icon.svg',
  '/static/marked.min.js',
  '/static/fonts/PlusJakartaSans-latin.woff2',
  '/static/fonts/JetBrainsMono-latin.woff2',
  '/static/brands/antigravity.svg?v=7.23',
  '/static/brands/codex.png?v=7.23',
  '/static/brands/workbuddy.svg?v=7.23',
  '/static/app/ui.css?v=7.23',
  '/static/app/theme.css?v=7.23',
  '/static/app/idb.js?v=7.23',
  '/static/app/ui.js?v=7.23',
  '/static/app/cards.js?v=7.23',
  '/static/app/remote.css?v=7.23',
  '/static/app/inbox.css?v=7.23',
  '/static/app/inbox.js?v=7.23',
  '/static/app/remote.js?v=7.23',
  '/static/qr.js?v=7.23',
  '/static/sha256-worker.js?v=7.23',
  '/static/app/webhooks.js?v=7.23',
  '/static/app/mounts.js?v=7.23',
  '/static/app/updater.js?v=7.23',
  '/static/app/uploads.js?v=7.23',
  '/static/app/flow.css?v=7.23',
  '/static/app/flow.js?v=7.23',
  '/static/app/workbench.css?v=7.23',
  '/static/app/applications.css?v=7.23',
  '/static/app/composer.css?v=7.23',
  '/static/app/notifications.css?v=7.23',
  '/static/app/workbench.js?v=7.23',
  '/static/app/main.js?v=7.23',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(PRECACHE_URLS)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k.startsWith('agent-bridge-shell-') && k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  event.waitUntil(self.clients.claim());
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
    caches.match(req,{cacheName:CACHE_NAME}).then((cached) => cached || netPromise).catch(() => req.mode === 'navigate' ? caches.match('/',{cacheName:CACHE_NAME}) : Response.error())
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
      caches.match(req,{cacheName:CACHE_NAME}).then((cached) => cached || fetch(req).then((resp) => {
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
  // The same reference for cold starts and existing windows. A fragment stays off the wire.
  const target = {id:d.id, nodeId:d.nodeId || 'local', agent:d.agent, sessionId:d.sessionId,
    turnId:d.turnId, interactionId:d.interactionId, ts:d.ts, test:!!d.test};
  const hash = '/#abNotice=' + encodeURIComponent(JSON.stringify(target));
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientsList) => {
      for (const client of clientsList) {
        if ('focus' in client && client.frameType !== 'nested' && ['/', '/index.html'].includes(new URL(client.url).pathname)) {
          client.postMessage({ type:'ab:notification', target });
          return client.focus();
        }
      }
      if (self.clients.openWindow) return self.clients.openWindow(hash);
    })
  );
});
