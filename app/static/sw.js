/* Al-Maktaba PWA service worker: caches the app shell, serves static assets
   cache-first, APIs network-first, and falls back to the offline page. */
const CACHE_NAME = "maktaba-shell-v3";
const PUBLIC_READ_API = new Set([
  "/api/stats", "/api/languages", "/api/filters", "/api/books", "/api/book",
  "/api/authors", "/api/author", "/api/daily", "/api/podcast/episodes"
]);
const OFFLINE_URL = "/offline.html";
const APP_SHELL = [
  "/",
  "/index.html",
  "/static/style.css",
  "/static/app.js",
  "/static/icon.svg",
  "/manifest.webmanifest",
  OFFLINE_URL
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => Promise.all(APP_SHELL.map((url) =>
        cache.add(url).catch(() => null)
      )))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys
        .filter((key) => key !== CACHE_NAME)
        .map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

function isCacheableResponse(response) {
  return Boolean(response) && response.ok && response.status === 200;
}

async function networkFirstApi(request) {
  const cache = await caches.open(CACHE_NAME);
  const url = new URL(request.url);
  // Never cache authenticated/per-user API responses in the shared browser
  // cache (sessions, messages, tokens, artifacts, profile, reader, auth).
  const skipCache = !PUBLIC_READ_API.has(url.pathname) || request.headers.has("Authorization");
  try {
    const response = await fetch(request);
    if (!skipCache && isCacheableResponse(response)) {
      cache.put(request, response.clone()).catch(() => {});
    }
    return response;
  } catch (err) {
    if (!skipCache) {
      const cached = await cache.match(request);
      if (cached) return cached;
    }
    return new Response(JSON.stringify({ error: "offline", detail: "This API is unavailable while offline." }), {
      status: 503,
      headers: { "Content-Type": "application/json; charset=utf-8" }
    });
  }
}

async function networkFirstDocument(request) {
  try {
    const response = await fetch(request);
    if (isCacheableResponse(response)) {
      const cache = await caches.open(CACHE_NAME);
      cache.put(request, response.clone()).catch(() => {});
    }
    return response;
  } catch (err) {
    const cache = await caches.open(CACHE_NAME);
    return (await cache.match(OFFLINE_URL)) || (await cache.match("/")) ||
      new Response("<h1>Offline</h1><p>You are offline and the app shell is not cached yet.</p>", {
        status: 503,
        headers: { "Content-Type": "text/html; charset=utf-8" }
      });
  }
}

async function networkFirst(request) {
  const cache = await caches.open(CACHE_NAME);
  try {
    const response = await fetch(request);
    if (isCacheableResponse(response)) {
      cache.put(request, response.clone()).catch(() => {});
    }
    return response;
  } catch (err) {
    const cached = await cache.match(request);
    if (cached) return cached;
    return new Response("Offline", { status: 503, statusText: "Offline" });
  }
}

async function cacheFirst(request) {
  const cache = await caches.open(CACHE_NAME);
  const cached = await cache.match(request);
  const network = fetch(request).then((response) => {
    if (isCacheableResponse(response)) {
      cache.put(request, response.clone()).catch(() => {});
    }
    return response;
  });
  if (cached) {
    // Serve cached static assets immediately and refresh them in the background.
    network.catch(() => {});
    return cached;
  }
  return network;
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;

  let url;
  try {
    url = new URL(request.url);
  } catch (err) {
    return;
  }
  if (url.origin !== self.location.origin) return;

  // Range requests (audio seeking) must pass straight through to the network.
  if (request.headers.has("range")) {
    event.respondWith(fetch(request));
    return;
  }

  const path = url.pathname;
  if (path.startsWith("/api/")) {
    event.respondWith(networkFirstApi(request));
    return;
  }
  if (path.startsWith("/audio/")) {
    event.respondWith(networkFirst(request));
    return;
  }
  if (path === "/manifest.webmanifest" || path.startsWith("/static/") || path === "/sw.js" ||
      path === OFFLINE_URL || path === "/icon.svg" || path.startsWith("/icons/")) {
    event.respondWith(networkFirst(request));
    return;
  }
  if (request.mode === "navigate") {
    event.respondWith(networkFirstDocument(request));
    return;
  }
  event.respondWith(networkFirst(request));
});

self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "SKIP_WAITING") {
    self.skipWaiting();
  }
});
