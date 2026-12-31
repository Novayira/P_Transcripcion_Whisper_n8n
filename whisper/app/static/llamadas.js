// Transcriptor — llamadas de audio y vídeo (WebRTC). El servidor solo pone en contacto a los navegadores;
// el sonido y la imagen van de un navegador a otro. Usa las utilidades de app.js y chat.js.
// Transcripción en directo (opcional): cada navegador corta su propio micrófono en frases y las manda al servidor,
// que las pasa por Whisper (en el mismo equipo) y reparte el texto, con quién lo dijo, a todos los de la llamada.
'use strict';

const calls = {
  ws: null, retry: 0, me: null, config: { ice: [], max: 6 },
  ringing: new Map(),    // id -> llamada entrante que está sonando
  current: null,         // llamada en la que estoy
  history: null,         // { activas, historial } de /api/llamadas
};

const canCall = () => !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.RTCPeerConnection);
const initials = (name) => (name || '?').split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join('').toUpperCase() || '?';
const callKind = (tipo) => (tipo === 'video' ? 'Videollamada' : 'Llamada de voz');

// --- Conexión con el servidor ---------------------------------------------------------

function callsConnect() {
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/llamadas/ws`);
  calls.ws = ws;
  ws.onopen = () => { calls.retry = 0; };
  ws.onmessage = (ev) => { try { callsMessage(JSON.parse(ev.data)); } catch (err) { console.warn(err); } };
  ws.onclose = (ev) => {
    if (calls.ws !== ws) return;
    calls.ws = null;
    if (calls.current) callCleanup('Se perdió la conexión con el servidor');
    for (const id of [...calls.ringing.keys()]) stopRinging(id);
    if (ev.code === 4401) return;                        // sin sesión
    calls.retry = Math.min(calls.retry + 1, 6);
    setTimeout(callsConnect, 1000 * calls.retry * calls.retry);
  };
}

function callsSend(message) {
  if (calls.ws && calls.ws.readyState === WebSocket.OPEN) { calls.ws.send(JSON.stringify(message)); return true; }
  toast('Sin conexión con el servidor. Reintentando…');
  return false;
}

function callsMessage(m) {
  const c = calls.current;
  switch (m.t) {
    case 'hola': calls.me = m.yo; break;
    case 'entrante': ring(m.llamada); break;
    case 'atendida': stopRinging(m.id); break;
    case 'terminada':
      stopRinging(m.id);
      if (c && c.id === m.id) {
        callCleanup({ sin_respuesta: 'No contesta', rechazada: 'Llamada rechazada', otro_dispositivo: 'Has entrado en la llamada desde otra página',
          cancelada: 'Llamada cancelada' }[m.estado] || 'Llamada finalizada');
      }
      refreshCalls();
      break;
    case 'creada': if (c && !c.id) { c.id = m.llamada.id; c.info = m.llamada; paintCall(); } refreshCalls(); break;
    case 'existe': if (c && !c.id) { c.id = m.llamada.id; c.info = m.llamada; callsSend({ t: 'unirse', id: c.id }); } break;
    case 'unido':
      if (c && c.id === m.llamada.id) {
        c.info = m.llamada;
        for (const uid of m.pares) addPeer(uid, true);
        c.tx.lines = m.lineas || [];
        if (m.llamada.transcribiendo) { setTranscribing(true, m.llamada.idioma); toast('Esta llamada se está transcribiendo'); }
        paintCall();
      }
      break;
    case 'transcripcion':
      if (c && c.id === m.id) {
        setTranscribing(m.activa, m.idioma);
        const who = m.por.id === calls.me ? 'Has' : `${m.por.nombre} ha`;
        toast(m.activa ? `${who} activado la transcripción de la llamada` : `${who} detenido la transcripción`);
      }
      break;
    case 'transcripcion_idioma':
      if (c && c.id === m.id) {
        c.tx.language = m.idioma;
        paintTx();
        const name = m.idioma === 'auto' ? 'detección automática' : (LANG_NAMES[m.idioma] || m.idioma).toLowerCase();
        toast(`${m.por.id === calls.me ? 'Has' : `${m.por.nombre} ha`} cambiado el idioma de la transcripción: ${name}`);
      }
      break;
    case 'texto': if (c && c.id === m.id) addLine(m.linea); break;
    case 'transcripcion_lenta':
      if (c && !c.tx.slowWarned) { c.tx.slowWarned = true; toast('La transcripción va con retraso: alguna frase se ha quedado sin transcribir'); }
      break;
    case 'entra': if (c && c.id === m.id) { c.people.set(m.usuario.id, m.usuario); addPeer(m.usuario.id, false); paintCall(); } break;
    case 'sale': if (c && c.id === m.id) { removePeer(m.usuario); paintCall(); } break;
    case 'senal': if (c && c.id === m.id) onSignal(m.de, m.datos || {}); break;
    case 'error':
      toast(m.mensaje);
      if (c && (!c.id || c.id === m.id) && !c.peers.size) callCleanup();
      break;
    default: break;
  }
}

// --- Llamada entrante ----------------------------------------------------------------

let ringTone = null;
function startTone() {
  if (ringTone) return;
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const beep = () => {
      for (const [at, f] of [[0, 660], [0.25, 880]]) {
        const o = ctx.createOscillator(), g = ctx.createGain();
        o.frequency.value = f; g.gain.value = 0.0001;
        o.connect(g).connect(ctx.destination);
        const t = ctx.currentTime + at;
        g.gain.exponentialRampToValueAtTime(0.12, t + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, t + 0.22);
        o.start(t); o.stop(t + 0.24);
      }
    };
    beep();
    ringTone = { ctx, timer: setInterval(beep, 2000) };
  } catch (err) { /* sin sonido */ }
}
function stopTone() {
  if (!ringTone) return;
  clearInterval(ringTone.timer);
  ringTone.ctx.close();
  ringTone = null;
}

function ring(info) {
  if (calls.current && calls.current.id === info.id) return;
  const fresh = !calls.ringing.has(info.id);
  calls.ringing.set(info.id, info);
  paintRinging();
  if (!calls.current) startTone();
  if (fresh) {
    const group = info.conv_tipo === 'grupo';
    notify(`${callKind(info.tipo)} entrante`, group ? `${info.de.nombre} llama al grupo «${info.nombre}»` : `${info.de.nombre} te está llamando`,
      '#/llamadas', `llamada-${info.id}`, { requireInteraction: true, renotify: true });
  }
}

function stopRinging(id) {
  closeNotification(`llamada-${id}`);
  calls.ringing.delete(id);
  paintRinging();
  if (!calls.ringing.size) stopTone();
}

function paintRinging() {
  let box = document.getElementById('incoming');
  if (!box) { box = el('div', { id: 'incoming', class: 'incoming', role: 'alertdialog', 'aria-live': 'assertive' }); document.body.append(box); }
  box.replaceChildren(...[...calls.ringing.values()].map((info) => {
    const group = info.conv_tipo === 'grupo';
    return el('div', { class: 'incoming-card' },
      el('span', { class: 'avatar avatar-lg' }, group ? icon('users', 22) : initials(info.de.nombre)),
      el('div', { class: 'item-main grow' },
        el('div', { class: 'item-title' }, info.nombre),
        el('div', { class: 'muted small' }, `${callKind(info.tipo)}${group ? ` · llama ${info.de.nombre}` : ''}`)),
      el('div', { class: 'incoming-actions' },
        el('button', { class: 'round-btn hang', type: 'button', title: 'Rechazar', 'aria-label': 'Rechazar',
          onclick: () => { callsSend({ t: 'rechazar', id: info.id }); stopRinging(info.id); } }, icon('phoneOff', 20)),
        info.tipo === 'video' ? el('button', { class: 'round-btn', type: 'button', title: 'Contestar solo con audio', 'aria-label': 'Contestar solo con audio',
          onclick: () => answer(info, false) }, icon('phone', 20)) : null,
        el('button', { class: 'round-btn accept', type: 'button', title: 'Contestar', 'aria-label': 'Contestar',
          onclick: () => answer(info, info.tipo === 'video') }, icon(info.tipo === 'video' ? 'video' : 'phone', 20))));
  }));
  box.hidden = !calls.ringing.size;
}

async function answer(info, video) {
  if (calls.current) {
    if (!confirm('Ya estás en una llamada. ¿Colgarla y contestar esta?')) return;
    hangUp();
  }
  stopRinging(info.id);
  if (await openCall({ id: info.id, info, conv: info.conv, tipo: info.tipo }, video)) callsSend({ t: 'unirse', id: info.id });
}

// --- Empezar o unirse ------------------------------------------------------------------

async function startCall(conv, tipo) {
  if (calls.current) { toast('Ya estás en una llamada'); showCall(); return; }
  if (await openCall({ id: null, info: null, conv, tipo }, tipo === 'video')) {
    if (!callsSend({ t: 'llamar', conv, tipo })) callCleanup();
  }
}

async function joinCall(info) {
  if (calls.current) { toast('Ya estás en una llamada'); showCall(); return; }
  if (await openCall({ id: info.id, info, conv: info.conv, tipo: info.tipo }, info.tipo === 'video')) callsSend({ t: 'unirse', id: info.id });
}

// Pide micrófono (y cámara) antes de llamar o contestar. Sin cámara sigue solo con audio.
async function getMedia(video) {
  const audio = { echoCancellation: true, noiseSuppression: true, autoGainControl: true };
  try {
    return await navigator.mediaDevices.getUserMedia({ audio, video: video ? { width: { ideal: 1280 }, height: { ideal: 720 } } : false });
  } catch (err) {
    if (!video) throw err;
    toast('No se puede usar la cámara: entras solo con audio');
    return navigator.mediaDevices.getUserMedia({ audio });
  }
}

async function openCall(base, video) {
  if (!canCall()) {
    toast('Las llamadas necesitan HTTPS (o abrir la app en localhost) y un navegador actual');
    return false;
  }
  let stream;
  try { stream = await getMedia(video); } catch (err) {
    toast('No se puede usar el micrófono. Revisa el permiso del navegador');
    return false;
  }
  calls.current = {
    ...base, local: stream, screen: null, mic: true, cam: stream.getVideoTracks().length > 0,
    peers: new Map(), people: new Map(), since: null, timer: null, hidden: false, ui: null,
    tx: { on: false, lines: [], panel: false, capture: null, slowWarned: false, language: txLanguage() },
  };
  buildCallUI();
  paintCall();
  return true;
}

// --- Conexiones con cada persona (una por persona: en grupo, todos con todos) -------------------

function signalTo(uid, datos) { const c = calls.current; if (c && c.id) callsSend({ t: 'senal', id: c.id, a: uid, datos }); }

function currentVideoTrack() {
  const c = calls.current;
  return c.screen ? c.screen.getVideoTracks()[0] : c.local.getVideoTracks()[0] || null;
}

function myState() { const c = calls.current; return { estado: { mic: c.mic, cam: !!currentVideoTrack(), pantalla: !!c.screen } }; }

function addPeer(uid, offerer) {
  const c = calls.current;
  if (!c || c.peers.has(uid)) return;
  const pc = new RTCPeerConnection({ iceServers: calls.config.ice });
  const peer = { uid, pc, stream: new MediaStream(), pendingIce: [], state: { mic: true, cam: false }, restarted: false, connected: false };
  c.peers.set(uid, peer);
  pc.ontrack = (ev) => { peer.stream.addTrack(ev.track); paintCall(); };
  pc.onicecandidate = (ev) => { if (ev.candidate) signalTo(uid, { ice: ev.candidate.toJSON() }); };
  pc.onconnectionstatechange = () => {
    if (pc.connectionState === 'connected') {
      peer.connected = true;
      if (!c.since) { c.since = Date.now(); tick(); }
    }
    if (pc.connectionState === 'failed' && offerer && !peer.restarted) { peer.restarted = true; pc.restartIce(); sendOffer(peer, true); }
    paintCall();
  };
  if (offerer) {
    // Siempre un canal de audio y otro de vídeo: activar la cámara o compartir pantalla después no obliga a renegociar
    pc.addTransceiver(c.local.getAudioTracks()[0] || 'audio', { direction: 'sendrecv' });
    pc.addTransceiver(currentVideoTrack() || 'video', { direction: 'sendrecv' });
    sendOffer(peer, false);
  }
  signalTo(uid, myState());
}

async function sendOffer(peer, iceRestart) {
  try {
    const offer = await peer.pc.createOffer(iceRestart ? { iceRestart: true } : undefined);
    await peer.pc.setLocalDescription(offer);
    signalTo(peer.uid, { sdp: peer.pc.localDescription.toJSON() });
  } catch (err) { console.warn(err); }
}

async function onSignal(uid, d) {
  const c = calls.current;
  if (!c.peers.has(uid)) addPeer(uid, false);
  const peer = c.peers.get(uid);
  try {
    if (d.sdp) {
      await peer.pc.setRemoteDescription(d.sdp);
      if (d.sdp.type === 'offer') {
        for (const t of peer.pc.getTransceivers()) {
          const kind = t.receiver.track.kind;
          t.direction = 'sendrecv';
          await t.sender.replaceTrack(kind === 'audio' ? c.local.getAudioTracks()[0] || null : currentVideoTrack());
        }
        await peer.pc.setLocalDescription(await peer.pc.createAnswer());
        signalTo(uid, { sdp: peer.pc.localDescription.toJSON() });
      }
      for (const cand of peer.pendingIce.splice(0)) await peer.pc.addIceCandidate(cand);
    } else if (d.ice) {
      if (peer.pc.remoteDescription) await peer.pc.addIceCandidate(d.ice); else peer.pendingIce.push(d.ice);
    } else if (d.estado) {
      peer.state = d.estado;
      paintCall();
    }
  } catch (err) { console.warn(err); }
}

function removePeer(uid) {
  const c = calls.current;
  const peer = c.peers.get(uid);
  if (!peer) return;
  peer.pc.close();
  c.peers.delete(uid);
  const p = c.people.get(uid);
  if (p) toast(`${p.nombre} ha salido de la llamada`);
}

async function setVideoTrack(track) {
  for (const peer of calls.current.peers.values()) {
    const t = peer.pc.getTransceivers().find((x) => x.receiver.track.kind === 'video');
    if (t) { try { await t.sender.replaceTrack(track); } catch (err) { console.warn(err); } }
  }
}

function broadcastState() { for (const uid of calls.current.peers.keys()) signalTo(uid, myState()); paintCall(); }

// --- Botones de la llamada -------------------------------------------------------------

function toggleMic() {
  const c = calls.current;
  c.mic = !c.mic;
  c.local.getAudioTracks().forEach((t) => { t.enabled = c.mic; });
  broadcastState();
}

async function toggleCam() {
  const c = calls.current;
  const track = c.local.getVideoTracks()[0];
  if (track) {                                  // apagar: se suelta la cámara (se apaga su luz)
    track.stop();
    c.local.removeTrack(track);
  } else {
    try {
      const s = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1280 }, height: { ideal: 720 } } });
      if (calls.current !== c) { s.getTracks().forEach((t) => t.stop()); return; }
      c.local.addTrack(s.getVideoTracks()[0]);
    } catch (err) { toast('No se puede usar la cámara. Revisa el permiso del navegador'); return; }
  }
  if (!c.screen) await setVideoTrack(currentVideoTrack());
  broadcastState();
}

async function toggleScreen() {
  const c = calls.current;
  if (c.screen) { stopScreen(); return; }
  try {
    c.screen = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
  } catch (err) { return; }
  c.screen.getVideoTracks()[0].onended = () => { if (calls.current === c && c.screen) stopScreen(); };
  await setVideoTrack(currentVideoTrack());
  broadcastState();
}

async function stopScreen() {
  const c = calls.current;
  c.screen.getTracks().forEach((t) => t.stop());
  c.screen = null;
  await setVideoTrack(currentVideoTrack());
  broadcastState();
}

function hangUp() {
  const c = calls.current;
  if (!c) return;
  if (c.id) callsSend({ t: 'colgar', id: c.id });
  callCleanup(c.peers.size ? 'Llamada finalizada' : null);
}

function callCleanup(message) {
  const c = calls.current;
  if (!c) return;
  calls.current = null;
  clearTimeout(c.timer);
  for (const peer of c.peers.values()) peer.pc.close();
  stopCapture(c);
  for (const s of [c.local, c.screen]) if (s) s.getTracks().forEach((t) => t.stop());
  if (c.ui) c.ui.root.remove();
  document.body.classList.remove('in-call');
  if (message) toast(message);
  if (c.id && c.tx.lines.length) afterCall(c);
  if (calls.ringing.size) startTone();
  refreshCalls();
}

window.addEventListener('pagehide', () => { if (calls.current && calls.current.id) callsSend({ t: 'colgar', id: calls.current.id }); });

// --- Transcripción en directo ------------------------------------------------------------
// Cada navegador envía solo su micrófono, cortado en frases (voz.js), por el WebSocket como audio binario.

const txLanguage = () => { try { return localStorage.getItem('idioma-llamadas') || 'es'; } catch (e) { return 'es'; } };

function setTranscribing(on, language) {
  const c = calls.current;
  if (!c) return;
  c.tx.on = on;
  if (language) c.tx.language = language;
  if (on) { c.tx.panel = true; c.tx.slowWarned = false; startCapture(c); } else stopCapture(c);
  paintTx();
}

async function startCapture(c) {
  if (c.tx.capture) return;
  c.tx.capture = 'preparando';
  try {
    const capture = await phraseCapture(c.local.getAudioTracks()[0], {
      muted: () => !c.mic,
      onPhrase: (pcm) => { if (c.tx.on && calls.current === c && calls.ws && calls.ws.readyState === WebSocket.OPEN) calls.ws.send(pcm); },
    });
    if (c.tx.capture !== 'preparando') { capture.stop(); return; }   // se detuvo mientras se preparaba
    c.tx.capture = capture;
  } catch (err) {
    console.warn(err);
    c.tx.capture = null;
    toast(err.message.startsWith('Este navegador') ? err.message : 'No se pudo preparar el micrófono para la transcripción');
  }
}

function stopCapture(c) {
  const capture = c.tx.capture;
  c.tx.capture = null;
  if (capture && capture.stop) capture.stop();
}

function txButton() {
  const c = calls.current;
  if (!c.id) { toast('Espera a que empiece la llamada'); return; }
  if (!c.tx.on && !c.tx.lines.length) { callsSend({ t: 'transcripcion', id: c.id, activa: true, idioma: txLanguage() }); return; }
  c.tx.panel = !c.tx.panel;                      // ya hay texto: el botón enseña u oculta el panel
  paintTx();
}

function addLine(line) {
  const c = calls.current;
  const lines = c.tx.lines;
  let i = lines.length;
  while (i > 0 && lines[i - 1].t > line.t) i--;   // llegan por orden de proceso; se muestran por orden de habla
  lines.splice(i, 0, line);
  paintTx();
}

function paintTx() {
  const c = calls.current;
  if (!c || !c.ui) return;
  const { tx } = c, ui = c.ui;
  const shown = tx.panel && (tx.on || tx.lines.length > 0);
  ui.root.classList.toggle('with-tx', shown);
  ui.txPanel.hidden = !shown;
  ui.txBadge.hidden = !tx.on;
  ui.txBtn.classList.toggle('on', tx.on);
  ui.txBtn.title = ui.txBtn.ariaLabel = !tx.on && !tx.lines.length ? 'Transcribir la llamada' : shown ? 'Ocultar la transcripción' : 'Ver la transcripción';
  ui.txToggle.textContent = tx.on ? 'Detener' : 'Reanudar';
  ui.txLang.value = tx.language;
  ui.txToggle.title = tx.on ? 'Detener la transcripción para todos' : 'Volver a transcribir la llamada';
  const list = ui.txList;
  const stick = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
  if (!tx.lines.length) {
    list.replaceChildren(el('p', { class: 'call-tx-empty' },
      'Habla con normalidad: lo que dice cada persona aparece aquí unos segundos después de cada frase.'));
  } else if (list.children.length !== tx.lines.length || list.querySelector('.call-tx-empty')) {
    list.replaceChildren(...tx.lines.map((l) => el('div', { class: `call-tx-line${l.usuario === calls.me ? ' mine' : ''}` },
      el('div', { class: 'call-tx-who' }, el('strong', {}, l.usuario === calls.me ? 'Tú' : l.nombre), el('span', {}, fmtCallTime(l.t * 1000))),
      el('p', {}, l.texto))));
  }
  if (stick) list.scrollTop = list.scrollHeight;
}

// Recientes: la transcripción de una llamada terminada se abre como una transcripción más del historial.
// withActa: además pide su acta (botón «Crear el acta» al colgar).
async function openCallTranscript(id, withActa) {
  try {
    const entry = await api(`/api/llamadas/${id}/historial?zona=${new Date().getTimezoneOffset()}`, { method: 'POST' });
    if (withActa && !entry.acta && !entry.acta_estado) {
      await api(`/api/transcripciones/${entry.id}/acta/generar`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      toast('Creando el acta: aparecerá en la transcripción cuando esté lista');
    }
    location.hash = `#/t/${entry.id}`;
    poll();                                      // que aparezca ya en el Historial
    return true;
  } catch (err) { toast(err.message); return false; }
}

// Al colgar una llamada transcrita: abrir su transcripción o crear el acta directamente
function afterCall(c) {
  document.querySelectorAll('.after-call').forEach((n) => n.remove());
  const name = c.info ? c.info.nombre : 'la llamada';
  const buttons = [
    el('button', { class: 'btn btn-primary btn-sm', type: 'button', disabled: true, onclick: () => go(true) }, icon('spark', 16), 'Crear el acta'),
    el('button', { class: 'btn btn-sm', type: 'button', disabled: true, onclick: () => go(false) }, icon('captions', 16), 'Ver la transcripción'),
  ];
  const note = el('div', { class: 'muted small' }, 'Terminando de transcribir las últimas frases…');
  const card = el('div', { class: 'after-call', role: 'dialog', 'aria-label': 'Llamada transcrita' },
    el('div', { class: 'after-call-head' }, el('span', { class: 'item-icon' }, icon('captions')),
      el('div', { class: 'grow' }, el('strong', {}, `Llamada con ${name} transcrita`), note),
      el('button', { class: 'icon-btn', type: 'button', title: 'Cerrar', 'aria-label': 'Cerrar', onclick: () => card.remove() }, icon('x', 18))),
    el('div', { class: 'account-actions' }, ...buttons));
  document.body.append(card);
  // Las frases dichas justo antes de colgar aún se están transcribiendo
  setTimeout(() => { buttons.forEach((b) => { b.disabled = false; }); note.textContent = c.tx.lines.length === 1 ? '1 frase transcrita' : `${c.tx.lines.length} frases transcritas`; }, 3000);
  async function go(withActa) {
    buttons.forEach((b) => { b.disabled = true; });
    if (await openCallTranscript(c.id, withActa)) card.remove(); else buttons.forEach((b) => { b.disabled = false; });
  }
}

// --- Pantalla de la llamada --------------------------------------------------------------

function roundButton(name, label, onclick, cls = '') {
  return el('button', { class: `round-btn ${cls}`, type: 'button', title: label, 'aria-label': label, onclick }, icon(name, 22));
}

function buildCallUI() {
  const c = calls.current;
  const title = el('div', { class: 'call-title' });
  const status = el('div', { class: 'call-status' });
  const grid = el('div', { class: 'call-grid' });
  const self = el('video', { class: 'call-self', autoplay: true, playsinline: true, muted: true });
  self.muted = true;
  const selfBox = el('div', { class: 'call-self-box' }, self, el('span', { class: 'call-self-off' }, icon('videoOff', 18)));
  const mic = roundButton('mic', 'Silenciar micrófono', toggleMic);
  const cam = roundButton('video', 'Apagar cámara', toggleCam);
  const screen = navigator.mediaDevices.getDisplayMedia && !matchMedia('(pointer: coarse)').matches
    ? roundButton('screen', 'Compartir pantalla', toggleScreen) : null;
  const txBtn = roundButton('captions', 'Transcribir la llamada', txButton);
  const txBadge = el('span', { class: 'call-tx-badge', hidden: true, title: 'Lo que se dice se está transcribiendo en el servidor del Transcriptor' },
    el('span', { class: 'dot' }), 'Transcribiendo');
  const txList = el('div', { class: 'call-tx-list', 'aria-live': 'polite' });
  const txToggle = el('button', { class: 'btn btn-sm', type: 'button',
    onclick: () => callsSend({ t: 'transcripcion', id: calls.current.id, activa: !calls.current.tx.on, idioma: txLang.value }) }, 'Detener');
  // Idioma en que se habla (para todos). Con «Detección automática» Whisper lo adivina en cada frase: sirve si se
  // mezclan idiomas, pero con frases cortas se equivoca más
  const txLang = el('select', { class: 'field call-tx-lang', 'aria-label': 'Idioma de la transcripción',
    onchange: () => {
      try { localStorage.setItem('idioma-llamadas', txLang.value); } catch (e) { /* */ }
      if (calls.current.tx.on) callsSend({ t: 'transcripcion', id: calls.current.id, activa: true, idioma: txLang.value });
      else calls.current.tx.language = txLang.value;
    } }, LANGUAGES.map(([code, name]) => el('option', { value: code }, name)));
  const txPanel = el('aside', { class: 'call-tx', hidden: true, 'aria-label': 'Transcripción' },
    el('header', { class: 'call-tx-head' },
      el('div', { class: 'grow' }, el('div', { class: 'call-tx-title' }, 'Transcripción'),
        el('div', { class: 'call-tx-note' }, 'En directo, en el servidor del Transcriptor')),
      txToggle,
      el('button', { class: 'icon-btn', type: 'button', title: 'Ocultar', 'aria-label': 'Ocultar la transcripción',
        onclick: () => { calls.current.tx.panel = false; paintTx(); } }, icon('x', 18))),
    el('label', { class: 'call-tx-langrow' }, icon('globe', 15), 'Idioma', txLang),
    txList);
  const mini = el('button', { class: 'call-mini-bar', type: 'button', onclick: showCall },
    el('span', { class: 'dot' }), el('span', { class: 'call-mini-text' }), el('span', { class: 'small' }, 'Volver'));
  const root = el('section', { class: 'call', role: 'dialog', 'aria-label': 'Llamada' },
    el('header', { class: 'call-head' },
      el('div', { class: 'item-main grow' }, title, status), txBadge,
      el('button', { class: 'icon-btn call-hide', type: 'button', title: 'Minimizar', 'aria-label': 'Minimizar', onclick: hideCall }, icon('minimize', 20))),
    grid, selfBox, txPanel,
    el('footer', { class: 'call-controls' }, mic, cam, screen, txBtn, roundButton('phoneOff', 'Colgar', hangUp, 'hang')),
    mini);
  document.body.append(root);
  document.body.classList.add('in-call');
  c.ui = { root, title, status, grid, self, selfBox, mic, cam, screen, mini, tiles: new Map(), txBtn, txBadge, txPanel, txList, txToggle, txLang };
}

function hideCall() { const c = calls.current; if (c) { c.hidden = true; c.ui.root.classList.add('mini'); document.body.classList.remove('in-call'); } }
function showCall() { const c = calls.current; if (c) { c.hidden = false; c.ui.root.classList.remove('mini'); document.body.classList.add('in-call'); } }

function fmtCallTime(ms) {
  const s = Math.floor(ms / 1000);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return `${h ? `${h}:` : ''}${String(m).padStart(h ? 2 : 1, '0')}:${String(r).padStart(2, '0')}`;
}

function tick() {
  const c = calls.current;
  if (!c) return;
  paintStatus();
  c.timer = setTimeout(tick, 1000);
}

function paintStatus() {
  const c = calls.current;
  const name = c.info ? c.info.nombre : 'Llamando…';
  let text;
  if (c.since) text = fmtCallTime(Date.now() - c.since);
  else if (c.peers.size) text = 'Conectando…';
  else if (c.info && c.info.conv_tipo === 'grupo' && c.info.de.id !== calls.me) text = 'Esperando a los demás…';
  else text = 'Llamando…';
  c.ui.title.textContent = name;
  c.ui.status.textContent = `${callKind(c.tipo)} · ${text}`;
  c.ui.mini.querySelector('.call-mini-text').textContent = `${name} · ${text}`;
}

function tile(uid) {
  const c = calls.current;
  let t = c.ui.tiles.get(uid);
  if (t) return t;
  const video = el('video', { autoplay: true, playsinline: true });
  const person = c.people.get(uid) || (c.info && c.info.participantes.find((p) => p.id === uid)) || (c.info && c.info.de.id === uid ? c.info.de : null);
  if (person) c.people.set(uid, person);
  const name = person ? person.nombre : '…';
  t = {
    video,
    node: el('div', { class: 'call-tile' }, video,
      el('div', { class: 'call-avatar' }, el('span', { class: 'avatar avatar-xl' }, initials(name))),
      el('div', { class: 'call-name' }, el('span', { class: 'call-muted', hidden: true }, icon('micOff', 14)), el('span', {}, name)),
      el('div', { class: 'call-wait' })),
  };
  c.ui.tiles.set(uid, t);
  return t;
}

function paintCall() {
  const c = calls.current;
  if (!c || !c.ui) return;
  const ui = c.ui;
  // Mi imagen
  const mine = currentVideoTrack();
  if (mine) { if (!ui.self.srcObject || ui.self.srcObject.getVideoTracks()[0] !== mine) ui.self.srcObject = new MediaStream([mine]); } else ui.self.srcObject = null;
  ui.selfBox.classList.toggle('off', !mine);
  ui.selfBox.classList.toggle('mirror', !!mine && !c.screen);
  ui.mic.classList.toggle('off', !c.mic);
  ui.mic.replaceChildren(icon(c.mic ? 'mic' : 'micOff', 22));
  ui.mic.title = ui.mic.ariaLabel = c.mic ? 'Silenciar micrófono' : 'Activar micrófono';
  const camOn = c.local.getVideoTracks().length > 0;
  ui.cam.classList.toggle('off', !camOn);
  ui.cam.replaceChildren(icon(camOn ? 'video' : 'videoOff', 22));
  ui.cam.title = ui.cam.ariaLabel = camOn ? 'Apagar cámara' : 'Encender cámara';
  if (ui.screen) { ui.screen.classList.toggle('on', !!c.screen); ui.screen.title = ui.screen.ariaLabel = c.screen ? 'Dejar de compartir' : 'Compartir pantalla'; }
  // Las demás personas
  const ids = [...c.peers.keys()];
  for (const [uid, t] of ui.tiles) if (!c.peers.has(uid)) { t.node.remove(); ui.tiles.delete(uid); }
  for (const uid of ids) {
    const peer = c.peers.get(uid), t = tile(uid);
    if (t.video.srcObject !== peer.stream) t.video.srcObject = peer.stream;
    const hasVideo = peer.state.cam && peer.stream.getVideoTracks().length > 0;
    t.node.classList.toggle('has-video', hasVideo);
    t.node.classList.toggle('screen', !!peer.state.pantalla);
    t.node.querySelector('.call-muted').hidden = peer.state.mic !== false;
    t.node.querySelector('.call-wait').textContent = peer.connected ? '' : 'Conectando…';
    if (t.node.parentNode !== ui.grid) ui.grid.append(t.node);
  }
  if (!ids.length) {
    const waiting = c.info && c.info.conv_tipo === 'directo' ? c.info.nombre : c.info ? c.info.nombre : '';
    if (!ui.grid.querySelector('.call-alone')) {
      ui.grid.replaceChildren(el('div', { class: 'call-alone' },
        el('span', { class: 'avatar avatar-xl pulse' }, c.info && c.info.conv_tipo === 'grupo' ? icon('users', 40) : initials(waiting)),
        el('p', {})));
    }
    ui.grid.querySelector('.call-alone p').textContent = c.id ? (c.info && c.info.conv_tipo === 'grupo' ? 'Avisando al grupo…' : `Llamando a ${waiting}…`) : 'Preparando la llamada…';
    const av = ui.grid.querySelector('.call-alone .avatar');
    if (c.info && c.info.conv_tipo !== 'grupo') av.textContent = initials(waiting);
  } else {
    const alone = ui.grid.querySelector('.call-alone');
    if (alone) alone.remove();
  }
  ui.grid.dataset.n = Math.min(ids.length, 6);
  paintStatus();
  paintTx();
}

// --- Sección «Llamadas» -----------------------------------------------------------------

async function refreshCalls() {
  try {
    calls.history = await api('/api/llamadas');
  } catch (err) { return; }
  let seen = '';
  try { seen = localStorage.getItem('llamadas-vistas') || ''; } catch (e) { /* */ }
  const missed = calls.history.historial.filter((h) => h.estado === 'perdida' && h.inicio > seen).length;
  const badge = document.getElementById('llamadas-count');
  if (badge) { badge.textContent = missed > 99 ? '99+' : missed; badge.hidden = !missed; }
  if (view && view.callsUpdate) view.callsUpdate();
}

function markCallsSeen() {
  try { localStorage.setItem('llamadas-vistas', new Date().toISOString().replace(/\.\d+Z$/, 'Z')); } catch (e) { /* */ }
  const badge = document.getElementById('llamadas-count');
  if (badge) badge.hidden = true;
}

const CALL_STATES = {
  completada: ['', 'Completada'], perdida: ['err', 'Perdida'], rechazada: ['', 'Rechazada'],
  sin_respuesta: ['', 'Sin respuesta'], cancelada: ['', 'Cancelada'], en_curso: ['run', 'En curso'],
};

function viewCalls(root) {
  const filter = el('input', { class: 'field', type: 'search', placeholder: 'Buscar contacto o grupo…', 'aria-label': 'Buscar contacto o grupo',
    oninput: () => paintContacts() });
  const live = el('div', { class: 'list' });
  const liveTitle = el('h2', { class: 'section-title' }, 'En curso');
  const contacts = el('div', { class: 'list contacts' });
  const recent = el('div', { class: 'list' });
  const warning = canCall() ? null : el('p', { class: 'card acta-error' }, icon('info', 18),
    'Este navegador no deja usar el micrófono ni la cámara en esta dirección. Las llamadas necesitan HTTPS o abrir la app en localhost.');

  root.append(
    el('div', { class: 'page-head' }, el('div', {}, el('h1', {}, 'Llamadas'),
      el('p', { class: 'muted' }, `Llamadas de voz y videollamadas con tus contactos y grupos (hasta ${calls.config.max} personas a la vez).`))),
    warning || '', liveTitle, live,
    el('div', { class: 'calls-cols' },
      el('section', {}, el('h2', { class: 'section-title' }, 'Llamar'),
        el('div', { class: 'toolbar' }, el('div', { class: 'search' }, icon('search', 16), filter)), contacts),
      el('section', {}, el('h2', { class: 'section-title' }, 'Recientes'), recent)));

  const callButtons = (conv, label) => el('div', { class: 'item-side' },
    el('button', { class: 'icon-btn call-btn', type: 'button', title: `Llamada de voz · ${label}`, 'aria-label': `Llamada de voz a ${label}`,
      onclick: (ev) => { ev.preventDefault(); startCall(conv, 'audio'); } }, icon('phone')),
    el('button', { class: 'icon-btn call-btn', type: 'button', title: `Videollamada · ${label}`, 'aria-label': `Videollamada a ${label}`,
      onclick: (ev) => { ev.preventDefault(); startCall(conv, 'video'); } }, icon('video')));

  let paintedContacts = '';
  function paintContacts() {
    if (!chat.loaded) { contacts.replaceChildren(el('p', { class: 'empty' }, 'Cargando…')); return; }
    const q = filter.value.trim().toLowerCase();
    const list = chat.list.filter((c) => c.estado === 'activo' && (isGroup(c) ? c.miembros > 1 : c.otro.estado === 'activo'))
      .filter((c) => !q || c.nombre.toLowerCase().includes(q) || (!isGroup(c) && c.otro.usuario.includes(q)))
      .sort((a, b) => (a.tipo === b.tipo ? a.nombre.localeCompare(b.nombre) : a.tipo === 'directo' ? -1 : 1));
    const key = JSON.stringify([q, list.map((c) => [c.id, c.nombre, c.miembros])]);
    if (key === paintedContacts) return;
    paintedContacts = key;
    if (!list.length) {
      contacts.replaceChildren(el('div', { class: 'empty card' }, icon('phone', 32),
        el('p', {}, q ? 'Nadie coincide con la búsqueda.' : 'Para llamar a alguien, primero tenéis que tener un chat o un grupo en común.'),
        q ? null : el('a', { class: 'btn', href: '#/chat' }, 'Ir a Chat')));
      return;
    }
    contacts.replaceChildren(...list.map((c) => el('div', { class: 'item contact' },
      el('span', { class: 'avatar' }, isGroup(c) ? icon('users', 16) : initials(c.nombre)),
      el('div', { class: 'item-main' }, el('div', { class: 'item-title' }, c.nombre),
        el('div', { class: 'muted small' }, isGroup(c) ? `Grupo · ${people(c.miembros)}` : c.otro.usuario)),
      callButtons(c.id, c.nombre))));
  }

  function paintHistory() {
    const h = calls.history;
    if (!h) { recent.replaceChildren(el('p', { class: 'empty' }, 'Cargando…')); return; }
    live.replaceChildren(...h.activas.map((a) => el('div', { class: 'item live' },
      el('span', { class: 'avatar' }, a.conv_tipo === 'grupo' ? icon('users', 16) : initials(a.nombre)),
      el('div', { class: 'item-main' }, el('div', { class: 'item-title' }, a.nombre),
        el('div', { class: 'muted small' }, `${callKind(a.tipo)} · ${people(a.participantes.length)} dentro`)),
      el('div', { class: 'item-side' }, el('button', { class: 'btn btn-primary btn-sm', type: 'button', onclick: () => joinCall(a) }, icon(a.tipo === 'video' ? 'video' : 'phone', 16), 'Unirse')))));
    live.hidden = liveTitle.hidden = !h.activas.length;
    if (!h.historial.length) {
      recent.replaceChildren(el('div', { class: 'empty card' }, icon('clock', 32), el('p', {}, 'Todavía no hay llamadas.')));
      return;
    }
    recent.replaceChildren(...h.historial.map((r) => {
      const [cls, text] = CALL_STATES[r.estado] || ['', r.estado];
      const dir = r.estado === 'perdida' ? 'missed' : r.saliente ? 'out' : 'in';
      return el('div', { class: `item call-row ${dir}` },
        el('span', { class: 'call-dir', title: r.saliente ? 'Saliente' : 'Entrante' }, icon(dir === 'out' ? 'arrowOut' : dir === 'missed' ? 'arrowMissed' : 'arrowIn', 18)),
        el('div', { class: 'item-main' }, el('div', { class: 'item-title' }, r.nombre),
          el('div', { class: 'item-meta' },
            el('span', {}, icon(r.tipo === 'video' ? 'video' : 'phone', 14), callKind(r.tipo)),
            el('span', { title: dateFmt.format(new Date(r.inicio)) }, fmtWhen(r.inicio)),
            r.segundos != null ? el('span', {}, icon('clock', 14), fmtCallTime(r.segundos * 1000)) : null,
            r.conv_tipo === 'grupo' && !r.saliente ? el('span', {}, `llamó ${r.de.nombre}`) : null)),
        el('div', { class: 'item-side' },
          cls || r.estado !== 'completada' ? el('span', { class: `chip ${cls}` }, text) : null,
          r.lineas && r.estado !== 'en_curso' ? el('button', { class: 'icon-btn call-btn', type: 'button', title: 'Abrir la transcripción',
            'aria-label': `Abrir la transcripción de la llamada con ${r.nombre}`, onclick: () => openCallTranscript(r.id) }, icon('captions')) : null,
          el('button', { class: 'icon-btn call-btn', type: 'button', title: 'Volver a llamar', 'aria-label': `Volver a llamar a ${r.nombre}`,
            onclick: () => startCall(r.conv, r.tipo) }, icon(r.tipo === 'video' ? 'video' : 'phone'))));
    }));
  }

  paintContacts();
  paintHistory();
  markCallsSeen();
  refreshCalls();
  return {
    name: 'llamadas',
    chatUpdate: async () => paintContacts(),
    callsUpdate: () => { paintHistory(); markCallsSeen(); },
  };
}

// Arranque (app.js lo llama cuando ya hay sesión)
async function callsInit() {
  try { calls.config = await api('/api/llamadas/config'); } catch (err) { /* valores por defecto */ }
  callsConnect();
  refreshCalls();
}
