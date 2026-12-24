// 우리약국(호치민) 주문 웹 — 도착 알림 표시 + 잠금화면 Web Push(VAPID) Service Worker
// - message: 페이지가 살아 있을 때 보낸 알림을 showNotification 으로 띄운다.
// - push   : 서버(VAPID Web Push)가 잠금화면으로 보낸 JSON {title, body, url, tag} 를 알림으로 띄운다.
// - notificationclick: 열린 /admin 탭을 포커스하거나 새 탭으로 연다.
self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

// 🔔 빈 tag("") 로 여러 알림이 하나로 합쳐져 조용히 대체되는 것을 막는다 — tag 가 없으면 고유값을 만든다.
function fallbackPushTag() {
  return "woori-" + Date.now() + "-" + Math.floor(Math.random() * 1000000);
}

self.addEventListener("message", (event) => {
  const data = event.data || {};
  if (data.type === "show-notification" && self.registration) {
    self.registration.showNotification(data.title || "우리약국", {
      body: data.body || "",
      tag: data.tag || fallbackPushTag(),
      icon: data.icon || "/icon-192.png?v=2",
      badge: data.badge || "/icon-192.png?v=2",
      data: { url: data.url || "/chat" },
      vibrate: [200, 100, 200],
      renotify: true,
      silent: false
    });
  }
});

// 📲 잠금화면 Web Push — {title, body, url, tag} JSON
self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (e) {
    try { data = { body: event.data ? event.data.text() : "" }; } catch (err) { data = {}; }
  }
  const title = data.title || "우리약국";
  const url = data.url || "/admin";
  const options = {
    body: data.body || "",
    icon: data.icon || "/icon-192.png?v=2",
    badge: data.badge || "/icon-192.png?v=2",
    tag: data.tag || fallbackPushTag(),
    renotify: true,
    requireInteraction: true,
    vibrate: [200, 100, 200],
    silent: false,
    data: { url: url }
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = (event.notification.data && event.notification.data.url) || "/admin";
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clients) => {
      // 이미 열린 /admin 탭이 있으면 그 탭을 포커스
      for (const client of clients) {
        if (client.url && client.url.indexOf(url) >= 0 && "focus" in client) return client.focus();
      }
      for (const client of clients) {
        if (url === "/chat" && client.url && client.url.indexOf("/chat") >= 0 && "focus" in client) return client.focus();
      }
      // 없으면 새 탭으로 연다
      if (self.clients.openWindow) return self.clients.openWindow(url);
      return undefined;
    })
  );
});
