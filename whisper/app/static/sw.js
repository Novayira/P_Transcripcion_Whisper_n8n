// Transcriptor — service worker: hace la app instalable y abre la pantalla correcta al pulsar un aviso.
// No guarda nada en caché: las transcripciones, los audios y los mensajes nunca se quedan en el dispositivo,
// y la app siempre es la última versión del servidor.
'use strict';

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (ev) => ev.waitUntil(self.clients.claim()));

// Sin conexión con el servidor: una página sencilla en vez del error del navegador
const OFFLINE = `<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Transcriptor</title><body style="font:16px system-ui,sans-serif;display:grid;place-items:center;min-height:90vh;margin:0;background:#111113;color:#f2f2f3;text-align:center">
<div><h1 style="font-size:22px">Sin conexión con el Transcriptor</h1><p style="color:#a1a1aa;max-width:320px">Comprueba que estás conectado a la red del equipo y vuelve a intentarlo.</p>
<button onclick="location.reload()" style="font:inherit;padding:10px 18px;border-radius:10px;border:0;background:#f2f2f3;color:#111113">Reintentar</button></div></body></html>`;

self.addEventListener('fetch', (ev) => {
  if (ev.request.mode !== 'navigate') return;   // el resto va directo a la red, como sin service worker
  ev.respondWith(fetch(ev.request).catch(() => new Response(OFFLINE, { headers: { 'Content-Type': 'text/html; charset=utf-8' } })));
});

self.addEventListener('notificationclick', (ev) => {
  ev.notification.close();
  const hash = (ev.notification.data && ev.notification.data.hash) || '';
  ev.waitUntil((async () => {
    const all = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    const open = all.find((c) => new URL(c.url).origin === self.location.origin);
    if (open) {
      await open.focus();
      if (hash) open.postMessage({ t: 'ir', hash });
      return;
    }
    await self.clients.openWindow(`/${hash}`);
  })());
});
