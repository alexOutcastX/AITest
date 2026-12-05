// Minimal service worker: makes the app installable. Market data always
// comes from the network; nothing is cached so prices are never stale.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', () => {});
