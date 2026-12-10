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
// Client.url is a creation URL, not a reliable view of an SPA's active section.
function confirmActiveSection(client, path) {
  try {
    const url = new URL(client.url);
    if (url.origin !== self.location.origin || !['/', '/valdymas', '/valdymas/'].includes(url.pathname) ||
        client.frameType === 'nested' || typeof client.postMessage !== 'function') return Promise.resolve(false);
  } catch (_) { return Promise.resolve(false); }
  return new Promise(resolve => {
    const channel = new MessageChannel();
    let done = false;
    const finish = active => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      channel.port1.close();
      resolve(active);
    };
    const timer = setTimeout(() => finish(false), 400);
    channel.port1.onmessage = event => finish(event.data?.active === true);
    try { client.postMessage({type: 'autovalta-notification-target', path}, [channel.port2]); }
    catch (_) { channel.port2.close(); finish(false); }
  });
}
self.addEventListener('notificationclick', event => {
  event.notification.close();
  const allowed = new Set(['/valdymas?skiltis=klientai', '/valdymas?skiltis=nustatymai', '/valdymas?skiltis=radaras']);
  const path = allowed.has(event.notification.data?.url) ? event.notification.data.url : '/valdymas?skiltis=klientai';
  const target = new URL(path, self.location.origin).href;
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
    const active = await Promise.all(windows.map(window => confirmActiveSection(window, path)));
    for (let i = 0; i < windows.length; i++) {
      if (!active[i]) continue;
      try {
        // Never navigate or switch a live owner's form. Reuse a window only
        // after that document confirms the destination is already visible.
        return await windows[i].focus();
      } catch (_) { /* A closed owner tab must not discard the click. */ }
    }
    return self.clients.openWindow(target);
  })());
});
