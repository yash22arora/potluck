// Potluck's service worker.
//
// Phase 1 keeps it small: it exists so the room can be added to a Home Screen,
// and it caches the page shell so the room opens instantly. The API is never
// cached — a stale dinner plan is worse than a slow one. Phase 7 adds the
// `push` handler for the evening nudge.

const SHELL = "potluck-shell-v1";
const SHELL_FILES = ["/static/room.html", "/static/room.css", "/static/room.js", "/static/icon.svg"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(SHELL).then((cache) => cache.addAll(SHELL_FILES)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((key) => key !== SHELL).map((key) => caches.delete(key))),
    ),
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname.startsWith("/api/")) return;

  // Network first, cached shell as the fallback when offline.
  const isPage = url.pathname.startsWith("/r/") || url.pathname.startsWith("/g/");
  event.respondWith(
    fetch(event.request)
      .then((response) => {
        if (response.ok && url.pathname.startsWith("/static/")) {
          const copy = response.clone();
          caches.open(SHELL).then((cache) => cache.put(event.request, copy));
        }
        return response;
      })
      .catch(() => caches.match(isPage ? "/static/room.html" : event.request)),
  );
});
