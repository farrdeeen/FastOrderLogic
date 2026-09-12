self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("push", (event) => {
  event.waitUntil(
    (async () => {
      let data = {};
      try {
        data = event.data ? event.data.json() : {};
      } catch {
        data = { body: event.data?.text?.() || "New WhatsApp message" };
      }

      // ── Incoming CALL ───────────────────────────────────────────────────
      // A call is not a message: it expires, it needs answering now, and it wants
      // Accept/Decline on the notification itself the way WhatsApp does. Chat
      // behaviour below is untouched — this is a separate branch on data.type.
      //
      // requireInteraction keeps it on screen until acted on (Android/desktop).
      // iOS supports neither actions nor requireInteraction, so there it lands as
      // a normal notification that opens the app — which is still the thing that
      // matters, because the ringing UI is inside.
      if (data.type === "call_incoming") {
        const callTitle = data.title || "Incoming call";
        await self.registration.showNotification(callTitle, {
          body: data.body || "",
          tag: data.tag || `call-${data.call_id}`,
          renotify: true,
          requireInteraction: true,
          silent: false,
          vibrate: [400, 200, 400, 200, 400],
          // Three actions, matching the in-app controls. SILENCE is not DECLINE:
          // it quietens this one device and leaves the call ringing everywhere
          // else, which is the distinction the whole ring model is built on.
          actions: [
            { action: "accept", title: "Accept" },
            { action: "decline", title: "Decline" },
            { action: "silence", title: "Silence" },
          ],
          data: {
            url: data.url || `${self.location.origin}/?page=calling`,
            call_id: data.call_id,
            kind: "call",
          },
        });
        return;
      }

      const title = data.title || "New WhatsApp message";
      const options = {
        body: data.body || "New WhatsApp message",
        tag: data.tag || `chat-${data.session_id || "new"}`,
        renotify: true,
        data: {
          url: data.url || self.location.origin,
          session_id: data.session_id,
          message_id: data.message_id,
          kind: data.kind,
          order_id: data.order_id,
        },
      };

      await self.registration.showNotification(title, options);
      if ("setAppBadge" in self.navigator) {
        try {
          await self.navigator.setAppBadge();
        } catch {
          // Badge support varies; notification itself is enough.
        }
      }
    })(),
  );
});

// The page tells the worker a call ended so a stale "Incoming call" does not sit
// on the lock screen after someone else answered.
self.addEventListener("message", (event) => {
  const data = event.data || {};
  if (data.type !== "call_cleared" || !data.call_id) return;
  event.waitUntil(
    self.registration
      .getNotifications({ tag: `call-${data.call_id}` })
      .then((list) => list.forEach((n) => n.close())),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();

  if (event.notification?.data?.kind === "call") {
    const callId = event.notification.data.call_id;
    const action = event.action || "open";

    // Silencing must NOT pull the app to the foreground — the point is to stop
    // the noise and carry on with whatever you were doing.
    if (action === "silence") {
      event.waitUntil(
        self.clients
          .matchAll({ type: "window", includeUncontrolled: true })
          .then((clients) =>
            clients.forEach((c) =>
              c.postMessage({ type: "call_action", action, call_id: callId }),
            ),
          ),
      );
      return;
    }

    const url = new URL(
      `/?page=calling&call_action=${action}&call=${callId}`,
      self.location.origin,
    ).href;
    event.waitUntil(
      self.clients
        .matchAll({ type: "window", includeUncontrolled: true })
        .then((clients) => {
          for (const client of clients) {
            if ("focus" in client) {
              client.postMessage({ type: "call_action", action, call_id: callId });
              return client.focus();
            }
          }
          return self.clients.openWindow(url);
        }),
    );
    return;
  }

  const targetUrl = new URL(
    event.notification?.data?.url || self.location.origin,
    self.location.origin,
  ).href;

  // Shipment alert: an open window is told which packet to show (it cannot be
  // navigated without reloading the app); a closed app is opened on the
  // deep link, which App.jsx reads on boot.
  if (event.notification?.data?.kind === "shipment") {
    const orderId = event.notification.data.order_id;
    event.waitUntil(
      self.clients
        .matchAll({ type: "window", includeUncontrolled: true })
        .then((clientList) => {
          for (const client of clientList) {
            if ("focus" in client) {
              client.postMessage({ type: "shipment_notification_click", order_id: orderId });
              return client.focus();
            }
          }
          if (self.clients.openWindow) return self.clients.openWindow(targetUrl);
          return undefined;
        }),
    );
    return;
  }

  event.waitUntil(
    self.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then((clientList) => {
        for (const client of clientList) {
          if ("focus" in client) {
            client.postMessage({
              type: "chat_notification_click",
              session_id:
                event.notification?.data?.session_id ||
                event.notification?.data?.sessionId,
            });
            return client.focus();
          }
        }
        if (self.clients.openWindow) return self.clients.openWindow(targetUrl);
        return undefined;
      }),
  );
});
