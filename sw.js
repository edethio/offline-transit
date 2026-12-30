/* Stores the app itself. City packs are handled by the app and never pass through this cache. */
const FILES = ["assets/index-CF1JsVmd.css","assets/index-NpIqoCBE.js","assets/maplibre-gl-worker-CLgqgpg1.mjs","assets/paths-Ch4k2cz6.js","assets/stored-siBjpjBB.js","assets/streets-IAH30hCt.js","icon-180.png","icon-192.png","icon-512.png","index.html","licences.txt","manifest.webmanifest"], CACHE = 'app-cd1a0181b869';
self.addEventListener('install', event => event.waitUntil((async () => {
  const cache = await caches.open(CACHE);
  await cache.addAll(FILES.map(f => new Request(f, { cache: 'reload' }))); // all or nothing
  await self.skipWaiting();
})()));
self.addEventListener('activate', event => event.waitUntil((async () => {
  for (const name of await caches.keys()) if (name.startsWith('app-') && name !== CACHE) await caches.delete(name);
  await self.clients.claim();
})()));
self.addEventListener('fetch', event => {
  const { request } = event, url = new URL(request.url);
  if (request.method !== 'GET' || url.origin !== location.origin) return;
  const path = url.href.slice(registration.scope.length).split(/[?#]/)[0];
  const file = request.mode === 'navigate' ? 'index.html' : path;
  if (!FILES.includes(file)) return;
  event.respondWith((async () => await (await caches.open(CACHE)).match(file) ?? fetch(request))());
});
