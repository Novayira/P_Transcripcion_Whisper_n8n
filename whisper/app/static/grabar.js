// Transcriptor — grabar una reunión desde el navegador (Transcribir > Grabar una reunión).
// Mientras se graba, cada frase se envía al servidor (/api/directo/ws) y se ve su texto unos segundos después.
// Ese texto es provisional: al terminar se sube la grabación completa, que se transcribe entera como cualquier
// otro audio (más exacta y, si se pidió, distinguiendo quién habla y creando el acta).
'use strict';

const recording = { active: false };

function recordingType() {
  for (const [type, ext] of [['audio/webm;codecs=opus', 'webm'], ['audio/webm', 'webm'], ['audio/mp4', 'm4a'], ['audio/ogg;codecs=opus', 'ogg']]) {
    if (MediaRecorder.isTypeSupported(type)) return { type, ext };
  }
  return { type: '', ext: 'webm' };
}

async function startRecording(opts) {
  if (recording.active) { showRecording(); return; }
  if (typeof calls !== 'undefined' && calls.current) { toast('Termina la llamada antes de grabar una reunión'); return; }
  let stream;
  try {
    // Sin cancelación de eco: en una sala no hay altavoz que cancelar, y recorta las voces lejanas
    stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: true, autoGainControl: true } });
  } catch (err) {
    toast(err.name === 'NotAllowedError' ? 'Permite el acceso al micrófono para grabar' : 'No se encontró ningún micrófono');
    return;
  }
  const format = recordingType();
  const r = Object.assign(recording, {
    active: true, paused: false, stream, opts, format, chunks: [], lines: [], ws: null, capture: null, live: 'conectando',
    startedAt: Date.now(), pausedAt: 0, pausedFor: 0, minimized: false, wakeLock: null, slowWarned: false,
  });
  r.recorder = new MediaRecorder(stream, format.type ? { mimeType: format.type, audioBitsPerSecond: 64000 } : {});
  r.recorder.ondataavailable = (ev) => { if (ev.data.size) r.chunks.push(ev.data); };
  r.recorder.start(1000);
  buildRecordingUI();
  keepAwake();
  connectLive();
  r.timer = setInterval(paintRecording, 1000);
  paintRecording();
}

// --- Texto en directo ---------------------------------------------------------------

function connectLive() {
  const r = recording;
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/directo/ws`);
  ws.binaryType = 'arraybuffer';
  r.ws = ws;
  ws.onopen = async () => {
    ws.send(JSON.stringify({ t: 'idioma', idioma: r.opts.language }));
    try {
      r.capture = await phraseCapture(r.stream.getAudioTracks()[0], {
        muted: () => r.paused,
        onPhrase: (pcm) => { if (ws.readyState === WebSocket.OPEN) ws.send(pcm); },
      });
      r.live = 'ok';
    } catch (err) { console.warn(err); r.live = 'sin'; }
    paintRecording();
  };
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.t === 'texto') { r.lines.push(m.linea); paintRecording(true); }
    if (m.t === 'lenta' && !r.slowWarned) { r.slowWarned = true; toast('El servidor va con retraso: el texto en directo se salta algunas frases. La grabación sigue completa.'); }
  };
  ws.onclose = () => {
    if (r.ws !== ws || !r.active) return;
    if (r.capture) { r.capture.stop(); r.capture = null; }
    r.live = 'sin';
    paintRecording();
    setTimeout(() => { if (r.active && r.ws === ws) connectLive(); }, 3000);   // reintenta: la grabación no se corta
  };
}

async function keepAwake() {
  // Que la pantalla del móvil no se apague y corte la grabación
  try { if (navigator.wakeLock) recording.wakeLock = await navigator.wakeLock.request('screen'); } catch (err) { /* no disponible */ }
}
document.addEventListener('visibilitychange', () => { if (recording.active && !document.hidden && !recording.wakeLock) keepAwake(); });

// --- Pausar, terminar, descartar ----------------------------------------------------

function elapsed() {
  const r = recording;
  return (Date.now() - r.startedAt - r.pausedFor - (r.paused ? Date.now() - r.pausedAt : 0)) / 1000;
}

function togglePause() {
  const r = recording;
  if (r.paused) { r.pausedFor += Date.now() - r.pausedAt; r.recorder.resume(); } else { r.pausedAt = Date.now(); r.recorder.pause(); }
  r.paused = !r.paused;
  paintRecording();
}

function finishRecording(keep) {
  const r = recording;
  if (!r.active) return;
  if (!keep && !confirm('¿Descartar la grabación? Se perderá todo lo grabado.')) return;
  if (keep && elapsed() < 2) { toast('La grabación es demasiado corta'); return; }
  r.active = false;
  clearInterval(r.timer);
  if (r.capture) r.capture.stop();
  if (r.ws) { const ws = r.ws; r.ws = null; ws.close(); }
  if (r.wakeLock) { r.wakeLock.release().catch(() => {}); r.wakeLock = null; }
  r.recorder.onstop = () => {
    r.stream.getTracks().forEach((t) => t.stop());
    r.ui.root.remove();
    document.body.classList.remove('rec-on');
    if (!keep) { toast('Grabación descartada'); return; }
    const d = new Date(r.startedAt);
    const pad = (n) => String(n).padStart(2, '0');
    const name = `Reunión ${pad(d.getDate())}-${pad(d.getMonth() + 1)}-${d.getFullYear()} ${pad(d.getHours())}.${pad(d.getMinutes())}.${r.format.ext}`;
    const file = new File(r.chunks, name, { type: r.format.type.split(';')[0] || 'audio/webm' });
    addFiles([file], r.opts);
    toast('Grabación terminada: se está subiendo para transcribirla entera');
    if (!location.hash.startsWith('#/transcribir') && location.hash !== '') location.hash = '#/transcribir';
  };
  if (r.recorder.state !== 'inactive') r.recorder.stop(); else r.recorder.onstop();
}

// --- Pantalla ---------------------------------------------------------------------------

function buildRecordingUI() {
  const r = recording;
  const time = el('strong', { class: 'rec-time' }, '0:00');
  const state = el('div', { class: 'muted small rec-state' });
  const meter = el('span', { class: 'rec-meter' }, el('span', {}));
  const pause = el('button', { class: 'btn', type: 'button', onclick: togglePause });
  const list = el('div', { class: 'rec-list', 'aria-live': 'polite' });
  const miniText = el('span', { class: 'rec-mini-text' });
  const root = el('section', { class: 'rec', role: 'dialog', 'aria-label': 'Grabando una reunión' },
    el('header', { class: 'rec-head' },
      el('span', { class: 'rec-dot', 'aria-hidden': 'true' }),
      el('div', { class: 'grow' }, el('div', { class: 'rec-title' }, 'Grabando la reunión ', time), state),
      meter,
      el('button', { class: 'icon-btn', type: 'button', title: 'Minimizar', 'aria-label': 'Minimizar', onclick: () => { r.minimized = true; paintRecording(); } }, icon('minimize', 18))),
    list,
    el('p', { class: 'muted small rec-note' }, icon('info', 14),
      ' Texto provisional. Al terminar se transcribe la grabación entera, con más precisión',
      r.opts.voices ? ' y distinguiendo quién habla' : '', r.opts.acta ? ', y se crea el acta' : '', '.'),
    el('footer', { class: 'rec-actions' },
      el('button', { class: 'btn btn-danger-ghost', type: 'button', onclick: () => finishRecording(false) }, icon('trash', 16), 'Descartar'),
      pause,
      el('button', { class: 'btn btn-primary', type: 'button', onclick: () => finishRecording(true) }, icon('stop', 16), 'Terminar y transcribir')),
    el('button', { class: 'rec-mini', type: 'button', onclick: showRecording },
      el('span', { class: 'rec-dot', 'aria-hidden': 'true' }), miniText, el('span', { class: 'small' }, 'Ver')));
  document.body.append(root);
  document.body.classList.add('rec-on');
  r.ui = { root, time, state, meter, pause, list, miniText };
}

function showRecording() { if (recording.active) { recording.minimized = false; paintRecording(); } }

function paintRecording(newLine) {
  const r = recording;
  if (!r.ui) return;
  const ui = r.ui, clock = fmtClock(elapsed());
  ui.root.classList.toggle('mini', r.minimized);
  ui.root.classList.toggle('paused', r.paused);
  ui.time.textContent = clock;
  ui.miniText.textContent = r.paused ? `En pausa · ${clock}` : `Grabando · ${clock}`;
  ui.pause.replaceChildren(icon(r.paused ? 'record' : 'pause', 16), r.paused ? 'Reanudar' : 'Pausar');
  ui.state.textContent = r.paused ? 'En pausa: no se graba nada'
    : r.live === 'ok' ? 'El texto aparece unos segundos después de cada frase'
      : r.live === 'conectando' ? 'Conectando con el servidor…'
        : 'Sin texto en directo ahora mismo (la grabación sigue)';
  const list = ui.list;
  if (!r.lines.length) {
    if (!list.querySelector('.rec-empty')) list.replaceChildren(el('p', { class: 'rec-empty muted' }, 'Habla con normalidad: aquí irá apareciendo lo que se dice.'));
  } else if (newLine || list.children.length !== r.lines.length) {
    const stick = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
    list.replaceChildren(...r.lines.map((l) => el('p', { class: 'rec-line' }, el('span', { class: 'seg-time' }, fmtClock(l.t)), el('span', {}, l.texto))));
    if (stick) list.scrollTop = list.scrollHeight;
  }
}

// Nivel del micrófono (para ver que capta algo), más fluido que el reloj
(function meterLoop() {
  if (recording.active && recording.ui && recording.capture && !recording.minimized) {
    const level = recording.paused ? 0 : Math.min(1, (recording.capture.level() || 0) * 12);
    recording.ui.meter.firstChild.style.transform = `scaleX(${level.toFixed(2)})`;
  }
  requestAnimationFrame(meterLoop);
}());
