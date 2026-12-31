// Transcriptor — app instalable (PWA) y avisos del sistema.
// Los avisos se crean en este mismo dispositivo mientras la app está abierta (aunque esté en segundo plano o
// minimizada). No se usa "web push": eso pasaría por los servidores de Google, Apple o Mozilla.
// Instalar la app y los avisos necesitan una conexión segura (https, o localhost en el propio ordenador).
'use strict';

const pwa = { prompt: null, registration: null };
const canNotify = () => window.isSecureContext && 'Notification' in window && 'serviceWorker' in navigator;
const notificationsOn = () => canNotify() && Notification.permission === 'granted' && pref('avisos', 'si') === 'si';
const isInstalled = () => matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
const isIOS = () => /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

if ('serviceWorker' in navigator && window.isSecureContext) {
  navigator.serviceWorker.register('/sw.js').then((r) => { pwa.registration = r; }).catch((err) => console.warn(err));
  // Al pulsar un aviso con la app ya abierta: ir a la pantalla del aviso
  navigator.serviceWorker.addEventListener('message', (ev) => {
    if (ev.data && ev.data.t === 'ir' && ev.data.hash) location.hash = ev.data.hash;
  });
}
window.addEventListener('beforeinstallprompt', (ev) => {
  ev.preventDefault();                       // el botón «Instalar» de Mi cuenta lo muestra cuando se pulsa
  pwa.prompt = ev;
  paintDevice();
});
window.addEventListener('appinstalled', () => { pwa.prompt = null; toast('Transcriptor instalado'); paintDevice(); });

// Un aviso del sistema, solo si la persona no está mirando la app (si la mira, ya ve el mensaje en pantalla).
// hash: pantalla que se abre al pulsarlo. tag: un aviso nuevo con el mismo tag sustituye al anterior.
async function notify(title, body, hash, tag, options = {}) {
  if (!notificationsOn() || (!document.hidden && document.hasFocus())) return;
  try {
    const registration = pwa.registration || await navigator.serviceWorker.ready;
    await registration.showNotification(title, {
      body, tag, data: { hash }, icon: '/static/iconos/icono-192.png', badge: '/static/iconos/icono-192.png', lang: 'es', ...options,
    });
  } catch (err) { console.warn(err); }
}

function closeNotification(tag) {
  if (!canNotify() || !pwa.registration) return;
  pwa.registration.getNotifications({ tag }).then((list) => list.forEach((n) => n.close())).catch(() => {});
}

// --- Mi cuenta > En este dispositivo ---------------------------------------------

const deviceRows = { install: null, notifications: null };

function installRow() {
  deviceRows.install = el('div', { class: 'device-row' });
  paintDevice();
  return deviceRows.install;
}

function notificationsRow() {
  deviceRows.notifications = el('div', { class: 'device-row' });
  paintDevice();
  return deviceRows.notifications;
}

function deviceRow(iconName, title, text, action) {
  return [el('span', { class: 'item-icon' }, icon(iconName)),
    el('div', { class: 'grow' }, el('strong', {}, title), el('div', { class: 'muted small' }, text)), action];
}

function paintDevice() {
  const install = deviceRows.install, notes = deviceRows.notifications;
  if (install) {
    let text, action = null;
    if (isInstalled()) text = 'Ya la estás usando como app instalada.';
    else if (!window.isSecureContext) text = 'Para instalarla, el Transcriptor tiene que abrirse con una dirección segura (https). Lo prepara quien gestiona el acceso desde fuera.';
    else if (pwa.prompt) {
      text = 'Ábrela desde la pantalla de inicio o el escritorio, a pantalla completa, como cualquier otra app.';
      action = el('button', { class: 'btn btn-primary', type: 'button', onclick: async () => {
        const ev = pwa.prompt;
        pwa.prompt = null;
        ev.prompt();
        await ev.userChoice;
        paintDevice();
      } }, icon('install', 16), 'Instalar');
    } else if (isIOS()) text = 'En Safari, pulsa el botón Compartir y luego «Añadir a pantalla de inicio».';
    else text = 'Abre el menú del navegador y elige «Instalar aplicación» o «Añadir a pantalla de inicio».';
    install.replaceChildren(...deviceRow('install', 'Instalar la app', text, action));
  }
  if (notes) {
    let text, action = null;
    if (!canNotify()) {
      text = window.isSecureContext ? 'Este navegador no permite avisos.' : 'Los avisos necesitan una dirección segura (https), igual que instalar la app.';
    } else if (Notification.permission === 'denied') {
      text = 'Los avisos están bloqueados para esta página: actívalos en los permisos del sitio del navegador.';
    } else if (notificationsOn()) {
      text = 'Avisa de llamadas, mensajes nuevos (sin mostrar su contenido) y transcripciones o actas listas mientras la app está abierta, aunque estés en otra.';
      action = el('button', { class: 'btn', type: 'button', onclick: () => { setPref('avisos', 'no'); paintDevice(); } }, 'Desactivar');
    } else {
      text = 'Recibe un aviso de llamadas, mensajes y transcripciones listas cuando estés en otra app o pestaña.';
      action = el('button', { class: 'btn btn-primary', type: 'button', onclick: async () => {
        const result = await Notification.requestPermission();
        setPref('avisos', result === 'granted' ? 'si' : 'no');
        if (result === 'granted') toast('Avisos activados');
        paintDevice();
      } }, icon('bell', 16), 'Activar avisos');
    }
    notes.replaceChildren(...deviceRow('bell', 'Avisos', text, action));
  }
}
