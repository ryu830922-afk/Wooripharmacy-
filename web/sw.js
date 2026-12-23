// 우리약국(호치민) 주문 웹 — 도착 알림 표시용 경량 Service Worker
// 잠금화면 Web Push(VAPID)는 아직 쓰지 않고, 페이지가 살아 있을 때 페이지가 보낸
// 알림을 showNotification 으로 띄우고, 알림을 누르면 주문창(/chat)을 여는 역할만 한다.
self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("message", (event) => {
  const data = event.data || {};
  if (data.type === "show-notification" && self.registration) {
    self.registration.showNotification(data.title || "우리약국", {
      body: data.body || "",
      tag: data.tag || "",
      icon: data.icon || "/icon-192.png",
      badge: data.badge || "/icon-192.png",
      data: { url: data.url || "/chat" },
      vibrate: [200, 100, 200],
      renotify: true
    });
  }
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = (event.notification.data && event.notification.data.url) || "/chat";
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clients) => {
      for (const client of clients) {
        if (client.url && client.url.indexOf(url) >= 0 && "focus" in client) return client.focus();
      }
      for (const client of clients) {
        if (client.url && client.url.indexOf("/chat") >= 0 && "focus" in client) return client.focus();
      }
      if (self.clients.openWindow) return self.clients.openWindow(url);
      return undefined;
    })
  );
});
