// Customer chat app service worker (scope /c/). Push notifications plus an
// offline app shell so the installed app opens without a network.
const SHELL = "chat-shell-v1";

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(SHELL).then((c) => c.addAll(["/c/", "/c/icon-192.png"])).catch(() => {}));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  // Page loads: network first, cached shell when offline.
  if (req.mode === "navigate" && url.pathname.startsWith("/c")) {
    event.respondWith(
      fetch(req)
        .then((res) => {
          const copy = res.clone();
          caches.open(SHELL).then((c) => c.put("/c/", copy));
          return res;
        })
        .catch(() => caches.match("/c/")),
    );
    return;
  }
  // Hashed build assets never change: cache first.
  if (url.pathname.startsWith("/c/assets/")) {
    event.respondWith(
      caches.match(req).then(
        (hit) =>
          hit ||
          fetch(req).then((res) => {
            const copy = res.clone();
            caches.open(SHELL).then((c) => c.put(req, copy));
            return res;
          }),
      ),
    );
  }
});

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    data = { body: event.data && event.data.text() };
  }
  event.waitUntil(
    (async () => {
      // No banner when the chat is already open and visible.
      const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      if (wins.some((w) => w.visibilityState === "visible")) {
        wins.forEach((w) => w.postMessage({ type: "push", data }));
        return;
      }
      await self.registration.showNotification(data.title || "New message", {
        body: data.body || "",
        tag: data.tag || "chat",
        renotify: true,
        icon: "/c/icon-192.png",
        badge: "/c/icon-192.png",
        data: { url: data.url || "/c/" },
      });
    })(),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = (event.notification.data && event.notification.data.url) || "/c/";
  event.waitUntil(
    (async () => {
      const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      for (const w of wins) {
        if (new URL(w.url).pathname.startsWith("/c")) {
          await w.focus();
          w.postMessage({ type: "open", url });
          return;
        }
      }
      await self.clients.openWindow(url);
    })(),
  );
});
