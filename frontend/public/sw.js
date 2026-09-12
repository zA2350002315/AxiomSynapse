/* AxiomSynapse 轻量 Service Worker
   策略（刻意保守，避免服务旧代码）：
   - 仅缓存 offline.html 作为离线兜底；
   - 页面导航一律 network-first，离线才回退 offline.html；
   - 绝不预缓存/返回 hashed 的 JS/CSS，因此不可能让用户跑到旧版本。 */
const OFFLINE_URL = "/offline.html";
const CACHE = "synapse-offline-v1";

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE).then((cache) => cache.add(OFFLINE_URL)).then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))),
    ).then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  if (req.mode === "navigate") {
    event.respondWith(
      fetch(req).catch(() => caches.match(OFFLINE_URL, { ignoreSearch: true })),
    );
  }
});
