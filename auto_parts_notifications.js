(() => {
  'use strict';
  const mount = document.getElementById('notificationSettings');
  const owner = document.getElementById('sharedAdmin');
  const panel = mount?.closest('[data-admin-panel]');
  if (!mount || !owner) return;
  // A notification worker must ask the document which private panel is
  // actually visible: its stored Client.url may predate SPA navigation.
  if ('serviceWorker' in navigator && typeof navigator.serviceWorker.addEventListener === 'function') {
    const targets = new Map([
      ['/valdymas?skiltis=klientai', 'clients'],
      ['/valdymas?skiltis=nustatymai', 'settings'],
      ['/valdymas?skiltis=radaras', 'radar']
    ]);
    navigator.serviceWorker.addEventListener('message', event => {
      if (!event.source || event.source !== navigator.serviceWorker.controller ||
          event.data?.type !== 'autovalta-notification-target') return;
      const port = event.ports?.[0], target = targets.get(event.data.path);
      if (!port) return;
      const active = !!target && !owner.hidden &&
        !!owner.querySelector('[data-admin-panel="' + target + '"]:not([hidden])');
      // Reply only with a boolean. No user data, URLs or form contents.
      try { port.postMessage({active}); } finally { port.close(); }
    });
  }
  const style = document.createElement('style');
  style.textContent = '#notificationSettings{max-width:680px;margin:26px 0;padding:20px;border:1px solid #42505c;border-radius:10px;background:#172029}#notificationSettings h4{margin:0 0 8px;font-size:19px}#notificationSettings p{overflow-wrap:anywhere}#notificationSettings .notification-actions{display:flex;flex-wrap:wrap;gap:8px}#notificationSettings button{width:auto;margin:0;padding:11px 15px;min-height:44px}#notificationSettings .notification-secondary{background:#293c4b;border:1px solid #52687b}#notificationSettings .notification-error{color:#ffc7be}#notificationSettings small{display:block;color:#aebdc9;margin-top:12px;line-height:1.55}@media(max-width:480px){#notificationSettings{padding:16px}#notificationSettings button{width:100%}}';
  document.head.append(style);
  // This is a fixed interface; all server and browser values use textContent.
  mount.innerHTML = '<h4>Telefono pranešimai</h4><p class="panelNote">Gaukite pranešimą šiame telefone, kai klientas pateikia užklausą svetainėje. Kliento kontaktai ir žinutė pranešime nerodomi. Bandomasis radaro pranešimas atveria radarą, tačiau automatinė skelbimų paieška dar neprijungta.</p><p id="notificationStatus" role="status" aria-live="polite">Atverkite nustatymus, kad patikrintumėte pranešimus.</p><div class="notification-actions"><button id="notificationEnable" type="button" disabled>Įjungti šiame įrenginyje</button><button id="notificationTest" class="notification-secondary" type="button" hidden>Išbandyti radaro pranešimą</button><button id="notificationDisable" class="notification-secondary" type="button" hidden>Išjungti šiame įrenginyje</button><button id="notificationRefresh" class="notification-secondary" type="button">Atnaujinti būseną</button></div><small id="notificationDeviceNote">Naršyklė paprašys jūsų leidimo. Įjungimas galioja šiam įrenginiui ir svetainės adresui.</small><small id="notificationDeliveryNote">Pranešimus siunčiame per naršyklės paslaugą. Jų gavimui reikia interneto ir telefone leidžiamų pranešimų. Visos užklausos visada išlieka skiltyje „Klientai“.</small>';
  const byId = id => document.getElementById(id);
  const enable = byId('notificationEnable'), disable = byId('notificationDisable'), test = byId('notificationTest');
  let config = null, device = null, currentSubscription = null, busy = false, lastLoad = 0, generation = 0;
  const pendingRequests = new Set();
  const subscriptionClaims = new Map();
  const initialDeviceNote = byId('notificationDeviceNote').textContent;
  const current = version => version === generation && !owner.hidden;
  const stale = () => Object.assign(new Error('Session changed'), {name: 'StaleNotificationSession'});
  function requireCurrent(version) { if (!current(version)) throw stale(); }
  const supported = () => window.isSecureContext && 'Notification' in window && 'serviceWorker' in navigator && 'PushManager' in window;
  function status(text, error = false) {
    byId('notificationStatus').textContent = text;
    byId('notificationStatus').classList.toggle('notification-error', error);
  }
  function controls() {
    const active = device?.enabled === true && supported() && Notification.permission === 'granted';
    enable.hidden = active;
    enable.disabled = busy || owner.hidden || !config || !supported() || Notification.permission === 'denied';
    test.hidden = !active;
    test.disabled = busy || owner.hidden;
    disable.hidden = !active && !currentSubscription;
    disable.disabled = busy || owner.hidden;
    byId('notificationRefresh').disabled = busy || owner.hidden;
  }
  async function api(path, body, version) {
    requireCurrent(version);
    const controller = new AbortController();
    pendingRequests.add(controller);
    const timeout = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch('/api/notifications/' + path, {method: body === undefined ? 'GET' : 'POST', credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
        ...(body === undefined ? {} : {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})});
      requireCurrent(version);
      const value = await response.json();
      requireCurrent(version);
      if (!response.ok) throw Error(value.error || 'Pranešimų nustatymai nepasiekiami. Bandykite dar kartą.');
      return value;
    } catch (error) {
      if (error.name === 'AbortError' || error instanceof TypeError) throw Error('Nepavyko pasiekti svetainės. Patikrinkite interneto ryšį ir bandykite dar kartą.');
      throw error;
    } finally { clearTimeout(timeout); pendingRequests.delete(controller); }
  }
  const decode = value => Uint8Array.from(atob(value.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - value.length % 4) % 4)), c => c.charCodeAt(0));
  function sameKey(subscription, publicKey) {
    const actual = subscription?.options?.applicationServerKey;
    if (!actual) return true;
    const a = new Uint8Array(actual), b = decode(publicKey);
    return a.length === b.length && a.every((value, i) => value === b[i]);
  }
  function latestTestMessage() {
    const latest = device?.latest_test;
    if (!latest) return false;
    const messages = {
      queued: latest.attempts ? 'Bandomasis radaro pranešimas laukia pakartotinio siuntimo.' : 'Bandomasis radaro pranešimas laukia siuntimo.',
      processing: 'Bandomasis radaro pranešimas siunčiamas.',
      sent: 'Pranešimų teikėjas priėmė bandomąjį radaro pranešimą. Patikrinkite telefono pranešimų juostą; gavimas telefone dar nepatvirtintas.',
      failed: 'Bandomojo radaro pranešimo siuntimas nepavyko. Patikrinkite telefono leidimus ir bandykite dar kartą.',
      cancelled: 'Bandomojo radaro pranešimo siuntimas atšauktas.'
    };
    if (!Object.hasOwn(messages, latest.status)) return false;
    status(messages[latest.status], latest.status === 'failed' || latest.status === 'cancelled');
    return true;
  }
  function readyMessage() {
    if (!supported()) {
      status('Ši naršyklė pranešimų nepalaiko. Telefone atverkite svetainę per Chrome.');
      return;
    }
    if (Notification.permission === 'denied') {
      status('Naršyklėje pranešimai užblokuoti. Svetainės leidimuose leiskite pranešimus, tada atnaujinkite būseną.', true);
      return;
    }
    if (device?.enabled) {
      if (!latestTestMessage()) status(device.needs_attention ? 'Pranešimai įjungti, tačiau paskutinis siuntimas nepavyko. Patikrinkite bandomuoju pranešimu.' : 'Pranešimai šiame įrenginyje įjungti. Patikrinkite juos bandomuoju pranešimu.', !!device.needs_attention);
    } else if (!latestTestMessage()) status('Pranešimai šiame įrenginyje dar neįjungti.');
    if (config) byId('notificationDeviceNote').textContent = 'Prijungtų įrenginių: ' + config.active_devices + ' iš ' + config.max_devices + '. Leidimas galioja šiai naršyklei ir svetainės adresui.';
  }
  async function load(force = false) {
    if (busy || owner.hidden || panel?.hidden || (!force && Date.now() - lastLoad < 15000)) return;
    busy = true;
    const version = ++generation;
    lastLoad = Date.now();
    controls();
    try {
      if (!supported()) { config = null; device = null; readyMessage(); return; }
      const value = await api('config', undefined, version);
      const registration = await navigator.serviceWorker.getRegistration('/');
      requireCurrent(version);
      const subscription = registration ? await registration.pushManager.getSubscription() : null;
      requireCurrent(version);
      const state = subscription ? await api('device', {endpoint: subscription.endpoint}, version) : null;
      requireCurrent(version);
      config = value;
      currentSubscription = subscription;
      device = subscription && !sameKey(subscription, value.public_key) ? null : state;
      readyMessage();
    } catch (error) { if (current(version)) status(error.message, true); }
    finally { if (current(version)) { busy = false; controls(); } }
  }
  async function action(run) {
    if (busy || owner.hidden) return;
    busy = true;
    const version = ++generation;
    controls();
    try { await run(version); }
    catch (error) {
      if (!current(version)) return;
      if (error.name === 'NotAllowedError') status('Pranešimams leidimas nesuteiktas. Juos galėsite įjungti naršyklės svetainės leidimuose.', true);
      else if (error.name === 'AbortError' || error.name === 'InvalidStateError') status('Naršyklei nepavyko prijungti pranešimų. Atnaujinkite puslapį ir bandykite dar kartą.', true);
      else status(error.message || 'Nepavyko pakeisti pranešimų nustatymų.', true);
    } finally { if (current(version)) { busy = false; controls(); } }
  }
  enable.addEventListener('click', () => action(async version => {
    if (!supported() || !config) throw Error('Atnaujinkite pranešimų būseną ir bandykite dar kartą.');
    const publicKey = config.public_key;
    // Permission is requested only after this explicit button press.
    const permission = await Notification.requestPermission();
    requireCurrent(version);
    if (permission !== 'granted') { readyMessage(); return; }
    status('Jungiamas šis įrenginys…');
    await navigator.serviceWorker.register('/auto_parts_notifications_sw.js', {scope: '/'});
    requireCurrent(version);
    let timer;
    const registration = await Promise.race([navigator.serviceWorker.ready, new Promise((_, reject) => {
      timer = setTimeout(() => reject(Error('Pranešimų paleidimas užtruko. Atnaujinkite puslapį ir bandykite dar kartą.')), 15000);
    })]).finally(() => clearTimeout(timer));
    requireCurrent(version);
    let existing = await registration.pushManager.getSubscription();
    requireCurrent(version);
    if (existing && !sameKey(existing, publicKey)) { await existing.unsubscribe(); requireCurrent(version); existing = null; }
    const created = !existing;
    const value = existing || await registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: decode(publicKey)});
    let enrolled = false;
    try {
      requireCurrent(version);
      subscriptionClaims.set(value.endpoint, version);
      const state = await api('subscribe', {subscription: value.toJSON(), public_key: publicKey}, version);
      requireCurrent(version);
      enrolled = true;
      device = state;
      currentSubscription = value;
      const updated = await api('config', undefined, version);
      requireCurrent(version);
      config = updated;
      readyMessage();
    } catch (error) {
      const claim = subscriptionClaims.get(value.endpoint);
      // Do not tear down an older, already opted-in subscription, or one that
      // a newer signed-in action has explicitly adopted while we were waiting.
      if (created && (!enrolled || !current(version)) && (claim === undefined || claim === version)) {
        await value.unsubscribe().catch(() => {});
        if (subscriptionClaims.get(value.endpoint) === version) subscriptionClaims.delete(value.endpoint);
      }
      throw error;
    }
  }));
  disable.addEventListener('click', () => action(async version => {
    let state = device;
    const subscription = currentSubscription;
    if (!state?.id && subscription) state = await api('device', {endpoint: subscription.endpoint}, version);
    requireCurrent(version);
    if (state?.id) await api('unsubscribe', {id: state.id}, version);
    requireCurrent(version);
    if (subscription) await subscription.unsubscribe();
    requireCurrent(version);
    if (subscription) subscriptionClaims.delete(subscription.endpoint);
    currentSubscription = null;
    device = null;
    const updated = await api('config', undefined, version);
    requireCurrent(version);
    config = updated;
    readyMessage();
  }));
  test.addEventListener('click', () => action(async version => {
    if (!device?.id) throw Error('Pirmiausia įjunkite pranešimus šiame įrenginyje.');
    await api('test', {id: device.id}, version);
    requireCurrent(version);
    status('Bandomasis radaro pranešimas paruoštas siųsti. Tikrinama siuntimo būsena…');
    const endpoint = currentSubscription?.endpoint;
    if (!endpoint) return;
    // Bounded polling only while the same owner session is active.
    // A provider accepting the push does not prove that the phone displayed it.
    for (let i = 0; i < 10; i++) {
      if (i) await new Promise(resolve => setTimeout(resolve, 2000));
      requireCurrent(version);
      device = await api('device', {endpoint}, version);
      requireCurrent(version);
      latestTestMessage();
      if (['sent', 'failed', 'cancelled'].includes(device?.latest_test?.status)) break;
    }
  }));
  byId('notificationRefresh').addEventListener('click', () => load(true));
  const observer = new MutationObserver(() => {
    if (owner.hidden) {
      generation++;
      for (const controller of pendingRequests) controller.abort();
      config = null; device = null; currentSubscription = null; lastLoad = 0; busy = false;
      status('Atverkite nustatymus, kad patikrintumėte pranešimus.');
      byId('notificationDeviceNote').textContent = initialDeviceNote;
      controls();
    }
    else load();
  });
  observer.observe(owner, {attributes: true, attributeFilter: ['hidden']});
  if (panel) observer.observe(panel, {attributes: true, attributeFilter: ['hidden']});
  document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
  controls();
  load();
})();
