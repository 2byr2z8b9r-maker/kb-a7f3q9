/* Service Worker（纯静态版）
   - data.json：网络优先，断网回缓存（课表过期也比空白强，但联网时一定拿新的）
   - .ics：永远走网络，不进缓存
   - 图标 / 启动图：缓存优先
   - 页面外壳：网络优先，断网回缓存
*/
const CACHE = "kb-static-v1";
const SHELL = [
  "./",
  "manifest.webmanifest",
  "icon-180.png",
  "icon-192.png",
  "icon-512.png",
  "splash/startup-390x844@3x.png",
];

self.addEventListener("install", (e) => {
  e.waitUntil(
    caches.open(CACHE)
      .then((c) => Promise.allSettled(SHELL.map((u) => c.add(u))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

function networkFirst(req, fallbackUrl) {
  return fetch(req)
    .then((resp) => {
      const copy = resp.clone();
      caches.open(CACHE).then((c) => c.put(req, copy)).catch(() => {});
      return resp;
    })
    .catch(() => caches.match(req).then((hit) => hit || (fallbackUrl ? caches.match(fallbackUrl) : undefined)));
}

self.addEventListener("fetch", (e) => {
  if (e.request.method !== "GET") return;
  const url = new URL(e.request.url);
  if (url.origin !== location.origin) return;
  if (url.pathname.endsWith(".ics")) return;            // 日历文件不要缓存

  if (url.pathname.endsWith("/data.json")) {
    e.respondWith(networkFirst(e.request));
    return;
  }
  if (/\.(png|jpg|svg|webp|ico)$/.test(url.pathname) || url.pathname.endsWith("manifest.webmanifest")) {
    e.respondWith(
      caches.match(e.request).then((hit) => hit || fetch(e.request).then((resp) => {
        const copy = resp.clone();
        caches.open(CACHE).then((c) => c.put(e.request, copy)).catch(() => {});
        return resp;
      }).catch(() => hit))
    );
    return;
  }
  e.respondWith(networkFirst(e.request, "./"));
});
