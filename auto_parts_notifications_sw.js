'use strict';
// Notifications only: never cache owner pages, contacts or inventory responses.
self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));
self.addEventListener('push', event => {
  let value = {};
  try { value = event.data ? event.data.json() : {}; } catch (_) {}
  if (!value || typeof value !== 'object' || Array.isArray(value)) value = {};
  const allowed = new Set(['/valdymas?skiltis=klientai', '/valdymas?skiltis=nustatymai', '/valdymas?skiltis=radaras']);
  const url = allowed.has(value.url) ? value.url : '/valdymas?skiltis=klientai';
  const body = typeof value.body === 'string' ? value.body.slice(0, 180) : 'Atverkite AUTOVALTA valdymo sistemą.';
  const tag = typeof value.tag === 'string' && /^autovalta-(inquiry|test)-[0-9a-f-]{36}$/.test(value.tag) ? value.tag : 'autovalta-owner';
  event.waitUntil(self.registration.showNotification('AUTOVALTA', {
    body, tag, icon: '/autovalta-logo.png', data: {url}, renotify: false
  }));
});
self.addEventListener('notificationclick', event => {
  event.notification.close();
  const allowed = new Set(['/valdymas?skiltis=klientai', '/valdymas?skiltis=nustatymai', '/valdymas?skiltis=radaras']);
  const path = allowed.has(event.notification.data?.url) ? event.notification.data.url : '/valdymas?skiltis=klientai';
  const target = new URL(path, self.location.origin).href;
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
    for (const window of windows) {
      try {
        const current = new URL(window.url);
        if (current.origin === self.location.origin && ['/valdymas','/valdymas/'].includes(current.pathname)) {
          const moved = await window.navigate(target);
          if (moved) return await moved.focus();
        }
      } catch (_) { /* A closed owner tab must not discard the click. */ }
    }
    return self.clients.openWindow(target);
  })());
});
