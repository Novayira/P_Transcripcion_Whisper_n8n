// Transcriptor — interfaz web (sin dependencias externas: funciona sin Internet).
'use strict';

const AUDIO_EXT = ['mp3', 'wav', 'm4a', 'ogg', 'oga', 'opus', 'flac', 'webm', 'mp4', 'aac', 'wma', 'mkv', 'mov'];
const LANGUAGES = [
  ['es', 'Español'], ['en', 'Inglés'], ['auto', 'Detección automática'], ['ca', 'Catalán'], ['gl', 'Gallego'],
  ['eu', 'Euskera'], ['pt', 'Portugués'], ['fr', 'Francés'], ['it', 'Italiano'], ['de', 'Alemán'],
];
const LANG_NAMES = Object.fromEntries(LANGUAGES.filter(([c]) => c !== 'auto'));
const ORIGINS = { web: 'Web', formulario: 'Formulario n8n', carpeta: 'Carpeta', acta: 'Formulario de actas', api: 'API' };
const ACTA_FORM = 'http://localhost:5678/form/acta';

const state = {
  entries: [],
  ratio: 0.25,
  uploads: [],          // subidas desde este navegador aún no terminadas
  sessionIds: loadSession(),
  search: '',
  detail: null,         // transcripción abierta (con segmentos)
  editing: false,
  dirty: false,
  loaded: false,
};
let view = null;        // { name, update() }
let pollTimer = null;
let skipHashCheck = false;

// --- Utilidades ---------------------------------------------------------------

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') node.className = v;
    else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (k === 'html') node.innerHTML = v;   // solo para iconos fijos
    else node.setAttribute(k, v === true ? '' : v);
  }
  for (const c of children.flat()) if (c != null && c !== false) node.append(c.nodeType ? c : String(c));
  return node;
}

const ICONS = {
  upload: '<path d="M12 16V4M7 9l5-5 5 5M5 20h14"/>',
  file: '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  cal: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/>',
  globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>',
  down: '<path d="M12 4v12M7 11l5 5 5-5M5 20h14"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16v4zM14 6l4 4"/>',
  trash: '<path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/>',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a1 1 0 0 1 1-1h10"/>',
  back: '<path d="M15 18l-6-6 6-6"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/>',
  check: '<path d="M5 12l5 5 9-10"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>',
  inbox: '<path d="M3 13h5l2 3h4l2-3h5M5 5h14l2 8v6H3v-6z"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  moon: '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>',
  acta: '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6M8 13h8M8 17h5"/>',
  mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 7l9 6 9-6"/>',
  notion: '<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M9 16V8l6 8V8"/>',
  spark: '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/><path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z"/>',
};
function icon(name, size = 18) {
  return el('span', {
    'aria-hidden': 'true', style: 'display:inline-flex',
    html: `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ICONS[name]}</svg>`,
  });
}

function fmtDuration(sec) {
  if (sec == null) return '';
  sec = Math.round(sec);
  if (sec < 60) return `${sec} s`;
  const h = Math.floor(sec / 3600), m = Math.floor(sec / 60) % 60, s = sec % 60;
  return h ? `${h} h ${String(m).padStart(2, '0')} min` : `${m} min${s ? ` ${s} s` : ''}`;
}
function fmtRemaining(sec) {
  if (sec < 45) return 'menos de 1 min';
  if (sec < 3600) return `unos ${Math.round(sec / 60)} min`;
  return `unas ${(sec / 3600).toFixed(1).replace('.', ',')} h`;
}
function fmtClock(sec) {
  sec = Math.floor(sec);
  const h = Math.floor(sec / 3600), m = Math.floor(sec / 60) % 60, s = String(sec % 60).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`;
}
const dateFmt = new Intl.DateTimeFormat('es-ES', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
const timeFmt = new Intl.DateTimeFormat('es-ES', { hour: '2-digit', minute: '2-digit' });
const dayFmt = new Intl.DateTimeFormat('es-ES', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
function startOfDay(d) { const x = new Date(d); x.setHours(0, 0, 0, 0); return x.getTime(); }
function dayLabel(iso) {
  const days = Math.round((startOfDay(Date.now()) - startOfDay(new Date(iso))) / 86400000);
  if (days === 0) return 'Hoy';
  if (days === 1) return 'Ayer';
  const s = dayFmt.format(new Date(iso));
  return s.charAt(0).toUpperCase() + s.slice(1);
}
function fmtWhen(iso) {
  const label = dayLabel(iso);
  return label === 'Hoy' || label === 'Ayer' ? `${label}, ${timeFmt.format(new Date(iso))}` : dateFmt.format(new Date(iso));
}
function extOf(name) { return (name.split('.').pop() || '').toLowerCase(); }

function toast(msg) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, 3200);
}

function loadSession() {
  try { return JSON.parse(sessionStorage.getItem('sesion') || '[]'); } catch (e) { return []; }
}
function saveSession() {
  try { sessionStorage.setItem('sesion', JSON.stringify(state.sessionIds.slice(-50))); } catch (e) { /* sin almacenamiento */ }
}

async function api(path, options = {}) {
  const res = await fetch(path, options);
  if (!res.ok) {
    let msg = `Error ${res.status}`;
    try { msg = (await res.json()).detail || msg; } catch (e) { /* respuesta sin JSON */ }
    throw new Error(msg);
  }
  return res.json();
}

const isActive = (e) => e.estado === 'en_cola' || e.estado === 'procesando';
const actaBusy = (e) => e.acta_estado === 'en_cola' || e.acta_estado === 'generando';

function statusChip(e) {
  const map = {
    en_cola: ['wait', 'En cola'], procesando: ['run', 'Transcribiendo'], lista: ['ok', 'Lista'], error: ['err', 'Error'],
  };
  const [cls, text] = map[e.estado] || ['', e.estado];
  return el('span', { class: `chip ${cls}` }, el('span', { class: 'dot' }), text);
}

// Texto de estado y fracción de progreso (null = indeterminado) de una transcripción en curso
function progressInfo(e) {
  if (e.estado === 'en_cola') {
    return { text: e.posicion_cola > 1 ? `En cola · hay ${e.posicion_cola - 1} audio(s) antes` : 'En cola · empieza enseguida', frac: 0 };
  }
  if (e.estado === 'procesando') {
    const p = e.progreso || 0, elapsed = e.segundos_procesando || 0;
    if (!e.duracion) return { text: 'Preparando el audio…', frac: null };
    let remaining = p > 0.03 ? elapsed * (1 - p) / p : Math.max(state.ratio * e.duracion - elapsed, 0);
    return {
      text: `Transcribiendo · ${Math.round(p * 100)} % · quedan ${fmtRemaining(remaining)} · ${fmtDuration(e.duracion)} de audio`,
      frac: p,
    };
  }
  if (e.estado === 'error') return { text: e.error || 'No se pudo transcribir', frac: null };
  return {
    text: [e.duracion ? `${fmtDuration(e.duracion)} de audio` : '', e.segundos_proceso != null ? `tardó ${fmtDuration(e.segundos_proceso)}` : ''].filter(Boolean).join(' · '),
    frac: 1,
  };
}

// Texto y fracción de progreso (estimada por tiempo) de un acta que se está creando
function actaProgressInfo(e) {
  if (e.acta_estado === 'en_cola') {
    return { text: e.acta_posicion > 1 ? `Acta en cola · hay ${e.acta_posicion - 1} antes` : 'Acta en cola · empieza enseguida', frac: 0 };
  }
  const elapsed = e.acta_segundos || 0, total = e.acta_estimado || 0;
  if (!total) return { text: 'Creando el acta…', frac: null };
  const left = total - elapsed;
  return {
    text: `Creando el acta · ${left > 30 ? `quedan ${fmtRemaining(left)}` : 'ya casi está'} (estimado)`,
    frac: Math.min(elapsed / total, 0.97),
  };
}

// Acción de acta dentro de una fila de lista (la fila ya es un enlace: no se puede anidar otro <a>)
function actaButton(e) {
  const go = (hash) => (ev) => { ev.preventDefault(); ev.stopPropagation(); location.hash = hash; };
  if (e.acta) {
    return el('button', { class: 'btn btn-sm btn-primary', type: 'button', title: 'Ver el acta de esta reunión', onclick: go(`#/t/${e.id}/acta`) },
      icon('acta', 15), 'Ver acta');
  }
  if (actaBusy(e)) return el('span', { class: 'chip run' }, el('span', { class: 'dot' }), 'Creando acta');
  if (e.estado !== 'lista') return null;
  return el('button', { class: 'btn btn-sm', type: 'button', title: 'Crear el acta de esta reunión con IA', onclick: go(`#/t/${e.id}/crear-acta`) },
    icon('spark', 15), 'Crear acta');
}

function progressBar(frac) {
  return el('div', { class: `progress${frac == null ? ' indeterminate' : ''}`, role: 'progressbar', 'aria-valuemin': 0, 'aria-valuemax': 100, 'aria-valuenow': frac == null ? null : Math.round(frac * 100) },
    el('div', { style: `width:${Math.round((frac || 0) * 100)}%` }));
}

// --- Sondeo del servidor --------------------------------------------------------

async function poll() {
  clearTimeout(pollTimer);
  try {
    const before = new Map(state.entries.map((e) => [e.id, e]));
    state.entries = await api('/api/transcripciones');
    state.loaded = true;
    for (const e of state.entries) {
      const old = before.get(e.id);
      if (old && isActive(old) && e.estado === 'lista' && state.sessionIds.includes(e.id)) {
        toast(`«${e.nombre}» ya está transcrito`);
      }
      if (old && actaBusy(old) && e.acta) toast(`El acta de «${e.nombre}» está lista`);
      if (old && actaBusy(old) && e.acta_estado === 'error') toast(`No se pudo crear el acta de «${e.nombre}»`);
    }
    if (state.entries.some(isActive) && !poll.ratioLoaded) {
      // Relación tiempo de proceso / duración en este equipo, para estimar antes de que haya progreso
      state.ratio = (await api('/api/estado')).ratio || 0.25;
      poll.ratioLoaded = true;
    }
    updateChrome();
    if (view && view.update) view.update();
  } catch (err) {
    console.warn(err);
  }
  const busy = state.entries.some(isActive) || state.entries.some(actaBusy) || state.uploads.length;
  pollTimer = setTimeout(poll, busy ? 1500 : 10000);
}

function updateChrome() {
  document.getElementById('history-count').textContent = state.entries.length;
  const running = state.entries.find((e) => e.estado === 'procesando');
  document.title = running && running.progreso != null && running.duracion
    ? `(${Math.round(running.progreso * 100)} %) Transcriptor` : 'Transcriptor';
}

// --- Subidas --------------------------------------------------------------------

function addFiles(files, language) {
  const rejected = [];
  for (const file of files) {
    if (!AUDIO_EXT.includes(extOf(file.name))) { rejected.push(file.name); continue; }
    state.uploads.push({ key: Math.random().toString(36).slice(2), file, language, sent: 0, error: null });
  }
  if (rejected.length) toast(`No es un audio compatible: ${rejected.join(', ')}`);
  if (view && view.update) view.update();
  pumpUploads();
}

function pumpUploads() {
  const next = state.uploads.find((u) => !u.busy && !u.error);
  if (!next || state.uploads.some((u) => u.busy)) return;
  next.busy = true;
  const form = new FormData();
  form.append('file', next.file);
  form.append('idioma', next.language);
  const xhr = new XMLHttpRequest();
  xhr.open('POST', '/api/transcripciones');
  xhr.upload.onprogress = (ev) => {
    if (ev.lengthComputable) { next.sent = ev.loaded / ev.total; if (view && view.update) view.update(); }
  };
  xhr.onload = () => {
    next.busy = false;
    if (xhr.status >= 200 && xhr.status < 300) {
      const entry = JSON.parse(xhr.responseText);
      state.sessionIds.push(entry.id);
      saveSession();
      state.entries.unshift(entry);
      state.uploads.splice(state.uploads.indexOf(next), 1);
    } else {
      next.error = 'No se pudo subir el archivo';
    }
    pumpUploads();
    poll();
  };
  xhr.onerror = () => { next.busy = false; next.error = 'Se perdió la conexión con el transcriptor'; if (view && view.update) view.update(); pumpUploads(); };
  xhr.send(form);
}

window.addEventListener('beforeunload', (ev) => {
  if (state.uploads.some((u) => !u.error) || state.dirty) { ev.preventDefault(); ev.returnValue = ''; }
});

// --- Vista: Transcribir --------------------------------------------------------

function viewTranscribe(root) {
  let language = 'es';
  try { language = localStorage.getItem('idioma') || 'es'; } catch (e) { /* sin almacenamiento */ }
  const input = el('input', { type: 'file', multiple: true, accept: AUDIO_EXT.map((x) => '.' + x).join(','), hidden: true,
    onchange: () => { addFiles(input.files, select.value); input.value = ''; } });
  const select = el('select', { class: 'field', id: 'idioma', onchange: () => { try { localStorage.setItem('idioma', select.value); } catch (e) { /* */ } } },
    LANGUAGES.map(([code, name]) => el('option', { value: code, selected: code === language }, name)));

  const drop = el('label', { class: 'dropzone', tabindex: 0,
    onkeydown: (ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); input.click(); } },
    ondragover: (ev) => { ev.preventDefault(); drop.classList.add('over'); },
    ondragleave: () => drop.classList.remove('over'),
    ondrop: (ev) => { ev.preventDefault(); drop.classList.remove('over'); addFiles(ev.dataTransfer.files, select.value); },
  },
  input,
  el('span', { class: 'drop-icon' }, icon('upload', 24)),
  el('span', { class: 'drop-title' }, 'Arrastra aquí tus audios o pulsa para elegirlos'),
  el('span', { class: 'drop-hint' }, 'Puedes elegir varios a la vez: se transcriben uno detrás de otro. MP3, WAV, M4A (notas de voz), OGG/OPUS (WhatsApp), FLAC, WEBM, MP4…'));

  const queueTitle = el('h2', { class: 'section-title' }, 'En curso y recientes');
  const queueList = el('div', { class: 'list' });

  root.append(
    el('section', { class: 'card' },
      el('div', { class: 'upload-head' },
        el('h1', {}, 'Transcribir audio'),
        el('label', { class: 'inline', for: 'idioma' }, 'Idioma del audio', select)),
      drop,
      el('p', { class: 'notice' }, icon('lock', 16),
        el('span', {}, 'El audio se procesa en este ordenador y no sale de él. Cuando termine de subirse puedes cerrar la página: la transcripción sigue y aparecerá en ',
          el('a', { href: '#/historial' }, 'Historial'), '.'))),
    el('div', { class: 'card promo' },
      el('span', { class: 'item-icon' }, icon('spark')),
      el('div', { class: 'grow' },
        el('strong', {}, '¿Es una reunión? Crea su acta con IA'),
        el('div', { class: 'muted small' }, 'Cuando el audio esté transcrito, pulsa «Crear acta» (en la transcripción o en el Historial): resumen ejecutivo, temas, decisiones y tareas con responsables. También puedes hacerlo todo de una vez con el formulario de actas de n8n.')),
      el('a', { class: 'btn', href: ACTA_FORM, target: '_blank', rel: 'noopener' }, icon('acta', 16), 'Formulario de actas')),
    queueTitle, queueList,
    el('p', { class: 'footer' }, 'También puedes usar el ', el('a', { href: 'http://localhost:5678/form/transcribir' }, 'formulario sencillo de n8n'),
      ' · Los .txt se guardan en la carpeta shared-data\\transcripciones'),
  );

  function update() {
    const active = state.entries.filter(isActive)
      .sort((a, b) => (a.estado === 'procesando' ? -1 : b.estado === 'procesando' ? 1 : (a.posicion_cola || 99) - (b.posicion_cola || 99)));
    const recent = state.entries.filter((e) => !isActive(e) && state.sessionIds.includes(e.id));
    const rows = [
      ...active.map(entryRow),
      ...state.uploads.map(uploadRow),
      ...recent.map(entryRow),
    ];
    queueTitle.hidden = queueList.hidden = rows.length === 0;
    queueList.replaceChildren(...rows);
  }

  function uploadRow(u) {
    const text = u.error ? u.error : u.busy ? `Subiendo · ${Math.round(u.sent * 100)} %` : 'Esperando para subirse';
    return el('div', { class: 'item' },
      el('span', { class: 'item-icon' }, icon('upload')),
      el('div', { class: 'item-main' },
        el('div', { class: 'item-title' }, u.file.name),
        el('div', { class: 'item-meta' }, el('span', {}, text)),
        u.error ? null : progressBar(u.busy ? u.sent : 0)),
      el('div', { class: 'item-side' },
        u.error
          ? el('button', { class: 'btn btn-sm', type: 'button', onclick: () => { u.error = null; pumpUploads(); update(); } }, 'Reintentar')
          : el('span', { class: 'chip wait' }, el('span', { class: 'dot' }), u.busy ? 'Subiendo' : 'Pendiente'),
        u.busy ? null : el('button', { class: 'icon-btn', type: 'button', title: 'Quitar', 'aria-label': 'Quitar',
          onclick: () => { state.uploads.splice(state.uploads.indexOf(u), 1); update(); } }, '✕')));
  }

  function entryRow(e) {
    const info = progressInfo(e);
    return el('a', { class: 'item', href: `#/t/${e.id}` },
      el('span', { class: 'item-icon' }, icon(e.estado === 'lista' ? 'check' : 'file')),
      el('div', { class: 'item-main' },
        el('div', { class: 'item-title' }, e.nombre),
        el('div', { class: 'item-meta' }, el('span', {}, info.text)),
        isActive(e) ? progressBar(info.frac) : null),
      el('div', { class: 'item-side' }, statusChip(e), actaButton(e)));
  }

  update();
  return { name: 'transcribir', update };
}

// --- Vista: Historial ----------------------------------------------------------

function viewHistory(root) {
  const input = el('input', { class: 'field', type: 'search', placeholder: 'Buscar por nombre o por texto…', value: state.search, 'aria-label': 'Buscar',
    oninput: () => { state.search = input.value; update(); } });
  const list = el('div', { class: 'list' });
  const counter = el('span', { class: 'muted small' });
  root.append(
    el('div', { class: 'upload-head' }, el('h1', {}, 'Historial'), counter),
    el('div', { class: 'toolbar' }, el('div', { class: 'search' }, icon('search', 16), input)),
    list,
  );

  function update() {
    const q = state.search.trim().toLowerCase();
    const items = q
      ? state.entries.filter((e) => e.nombre.toLowerCase().includes(q) || (e.texto || '').toLowerCase().includes(q))
      : state.entries;
    counter.textContent = q ? `${items.length} de ${state.entries.length}` : `${state.entries.length} transcripciones`;
    if (!state.loaded) { list.replaceChildren(el('p', { class: 'empty' }, 'Cargando…')); return; }
    if (!items.length) {
      list.replaceChildren(el('div', { class: 'empty card' }, icon('inbox', 36),
        el('p', {}, q ? 'Ninguna transcripción coincide con la búsqueda.' : 'Todavía no hay transcripciones.'),
        q ? null : el('a', { class: 'btn btn-primary', href: '#/transcribir' }, 'Transcribir un audio')));
      return;
    }
    const rows = [];
    let lastDay = null;
    for (const e of items) {
      const day = dayLabel(e.creado);
      if (day !== lastDay) { rows.push(el('div', { class: 'group-label' }, day)); lastDay = day; }
      rows.push(historyRow(e, q));
    }
    list.replaceChildren(...rows);
  }

  function historyRow(e, q) {
    let preview = e.vista_previa || '';
    if (q && e.texto && !e.nombre.toLowerCase().includes(q)) {
      const i = e.texto.toLowerCase().indexOf(q);
      if (i >= 0) preview = (i > 40 ? '…' : '') + e.texto.slice(Math.max(0, i - 40), i + 120);
    }
    const info = progressInfo(e);
    return el('a', { class: 'item', href: `#/t/${e.id}` },
      el('span', { class: 'item-icon' }, icon('file')),
      el('div', { class: 'item-main' },
        el('div', { class: 'item-title' }, e.nombre),
        el('div', { class: 'item-meta' },
          el('span', { title: dateFmt.format(new Date(e.creado)) }, icon('cal', 14), fmtWhen(e.creado)),
          e.duracion ? el('span', {}, icon('clock', 14), fmtDuration(e.duracion)) : null,
          e.idioma ? el('span', {}, icon('globe', 14), LANG_NAMES[e.idioma] || e.idioma) : null,
          el('span', {}, ORIGINS[e.origen] || e.origen),
          e.editado ? el('span', {}, icon('edit', 14), 'Editada') : null),
        isActive(e) || e.estado === 'error'
          ? el('div', { class: 'item-preview' }, info.text)
          : preview ? el('div', { class: 'item-preview' }, preview) : null,
        isActive(e) ? progressBar(info.frac) : null),
      el('div', { class: 'item-side' }, statusChip(e), actaButton(e)));
  }

  update();
  input.focus({ preventScroll: true });
  return { name: 'historial', update };
}

// --- Vista: Detalle (reproductor, edición, exportar) ---------------------------

function viewDetail(root, id, openActaForm) {
  let rendered = null;   // estado con el que se pintó la vista
  let audio = null, segEls = [], current = -1, follow = true;
  let actaFormOpen = false;
  const actaBtnSlot = el('div', { class: 'slot' });   // botón Ver acta / Crear acta, dentro de las acciones
  const actaSlot = el('div', {});                      // formulario, progreso o error del acta
  try { follow = localStorage.getItem('seguir') !== 'no'; } catch (e) { /* */ }

  root.append(el('a', { class: 'back', href: '#/historial' }, icon('back', 16), 'Historial'));
  const body = el('div', {}, el('p', { class: 'empty' }, 'Cargando…'));
  root.append(body);

  async function load() {
    try {
      state.detail = await api(`/api/transcripciones/${id}`);
      render();
    } catch (err) {
      body.replaceChildren(el('div', { class: 'empty card' }, icon('inbox', 36), el('p', {}, 'Esta transcripción no existe o se ha borrado.'),
        el('a', { class: 'btn', href: '#/historial' }, 'Volver al historial')));
    }
  }

  function render() {
    const e = state.detail;
    rendered = e.estado;
    state.editing = false;
    state.dirty = false;
    segEls = [];
    current = -1;

    const meta = el('div', { class: 'item-meta', style: 'margin-top:6px' },
      el('span', {}, icon('cal', 14), dateFmt.format(new Date(e.creado))),
      e.duracion ? el('span', {}, icon('clock', 14), fmtDuration(e.duracion)) : null,
      e.idioma ? el('span', {}, icon('globe', 14), LANG_NAMES[e.idioma] || e.idioma) : null,
      el('span', {}, ORIGINS[e.origen] || e.origen),
      e.editado && e.modificado ? el('span', {}, icon('edit', 14), `Editada ${fmtWhen(e.modificado)}`) : null);
    const titleBox = el('div', { class: 'detail-title' }, el('h1', {}, e.nombre), meta);
    const head = el('div', { class: 'detail-head' }, titleBox);

    if (e.estado !== 'lista') {
      body.replaceChildren(head, statusCard(e));
      return;
    }

    head.append(actions(e, titleBox));
    audio = el('audio', { controls: true, preload: 'metadata', src: `/api/transcripciones/${e.id}/audio` });
    const speed = el('select', { class: 'field', 'aria-label': 'Velocidad', onchange: () => { audio.playbackRate = Number(speed.value); } },
      ['0.75', '1', '1.25', '1.5', '2'].map((v) => el('option', { value: v, selected: v === '1' }, `${v.replace('.', ',')}×`)));
    const followBox = el('input', { type: 'checkbox', checked: follow,
      onchange: () => { follow = followBox.checked; try { localStorage.setItem('seguir', follow ? 'si' : 'no'); } catch (err) { /* */ } } });
    const player = el('div', { class: 'player' }, audio,
      el('div', { class: 'player-opts' },
        el('label', { class: 'inline' }, 'Velocidad', speed),
        el('label', { class: 'inline' }, followBox, 'Seguir el audio')));

    const transcript = el('div', { class: 'card transcript', id: 'transcript' });
    if (!e.segmentos.length) transcript.append(el('p', { class: 'empty' }, 'No se detectó voz en este audio.'));
    e.segmentos.forEach((s, i) => {
      const text = el('span', { class: 'seg-text' }, s.texto);
      const row = el('div', { class: 'seg', 'data-i': i },
        el('button', { class: 'seg-time', type: 'button', title: 'Escuchar desde aquí', onclick: (ev) => { ev.stopPropagation(); seek(i); } }, fmtClock(s.inicio)),
        text);
      row.addEventListener('click', () => { if (!state.editing) seek(i); });
      segEls.push({ row, text });
      transcript.append(row);
    });

    audio.addEventListener('timeupdate', () => highlight(audio.currentTime));
    body.replaceChildren(head, actaSlot, player, el('div', { id: 'edit-slot' }), transcript);
    if (openActaForm && !e.acta && !actaBusy(e)) actaFormOpen = true;
    openActaForm = false;
    paintActa();
  }

  // --- Acta: botón, formulario para crearla, progreso y errores ---
  function paintActa() {
    const e = state.detail;
    if (e.acta) {
      actaBtnSlot.replaceChildren(el('a', { class: 'btn btn-primary', href: `#/t/${e.id}/acta` }, icon('acta', 16), 'Ver acta'));
      actaSlot.replaceChildren();
      return;
    }
    if (actaBusy(e)) {
      const info = actaProgressInfo(e);
      actaBtnSlot.replaceChildren();
      actaSlot.replaceChildren(el('div', { class: 'card acta-status' }, icon('spark', 20),
        el('div', { class: 'grow' }, el('strong', {}, info.text), progressBar(info.frac),
          el('p', { class: 'muted small', style: 'margin:8px 0 0' }, 'La IA está redactando el acta en este ordenador. Puedes seguir usando el transcriptor o cerrar la página: el acta aparecerá aquí y en el Historial.'))));
      return;
    }
    actaBtnSlot.replaceChildren(el('button', { class: 'btn btn-primary', type: 'button',
      onclick: () => { actaFormOpen = true; paintActa(); } }, icon('spark', 16), 'Crear acta'));
    const error = e.acta_estado === 'error'
      ? el('div', { class: 'acta-error' }, icon('info', 16), el('span', {}, e.acta_error || 'No se pudo crear el acta.')) : null;
    actaSlot.replaceChildren(...[error, actaFormOpen ? actaForm(e) : null].filter(Boolean));
  }

  function actaForm(e) {
    const people = el('input', { class: 'field', id: 'acta-participantes', placeholder: 'Ana, Luis, Marta…', maxlength: 500 });
    const title = el('input', { class: 'field', id: 'acta-titulo', placeholder: e.nombre, maxlength: 200 });
    const create = el('button', { class: 'btn btn-primary', type: 'button', onclick: async () => {
      create.disabled = true;
      try {
        Object.assign(state.detail, await api(`/api/transcripciones/${e.id}/acta/generar`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ participantes: people.value, titulo: title.value }),
        }));
        actaFormOpen = false;
        paintActa();
        poll();
      } catch (err) { create.disabled = false; toast(err.message); }
    } }, icon('spark', 16), 'Crear acta');
    const form = el('div', { class: 'card acta-form' },
      el('div', {}, el('strong', {}, 'Crear el acta de esta reunión'),
        el('p', { class: 'muted small', style: 'margin:4px 0 0' },
          'Una IA instalada en este ordenador redacta el resumen ejecutivo, los temas, las decisiones y las tareas con responsables. Tarda unos minutos.')),
      el('div', { class: 'acta-fields' },
        el('label', { for: 'acta-participantes' }, 'Participantes ', el('span', { class: 'muted' }, '(opcional, separados por comas: ayuda a acertar quién hace cada tarea)'), people),
        el('label', { for: 'acta-titulo' }, 'Título ', el('span', { class: 'muted' }, '(opcional)'), title)),
      el('div', { class: 'actions' },
        el('button', { class: 'btn', type: 'button', onclick: () => { actaFormOpen = false; paintActa(); } }, 'Cancelar'),
        create));
    setTimeout(() => people.focus(), 0);
    return form;
  }

  function statusCard(e) {
    const info = progressInfo(e);
    return el('div', { class: 'card status-card' },
      statusChip(e),
      el('div', { class: 'grow' }, el('div', {}, info.text), isActive(e) ? progressBar(info.frac) : null,
        isActive(e) ? el('p', { class: 'muted small', style: 'margin:8px 0 0' }, 'Puedes cerrar esta página; la transcripción continúa.') : null),
      e.estado === 'en_cola' || e.estado === 'error' ? el('button', { class: 'btn btn-danger', type: 'button', onclick: () => remove(e) }, icon('trash', 16), e.estado === 'error' ? 'Borrar' : 'Cancelar') : null);
  }

  function actions(e, titleBox) {
    const menu = el('div', { class: 'menu-list', hidden: true },
      exportLink(e, 'txt', 'Texto (.txt)', 'Solo el texto'),
      exportLink(e, 'docx', 'Word (.docx)', 'Con marcas de tiempo'),
      exportLink(e, 'srt', 'Subtítulos (.srt)', 'Para vídeos (VLC, YouTube…)'));
    const menuBtn = el('button', { class: 'btn', type: 'button', 'aria-haspopup': 'true', 'aria-expanded': 'false',
      onclick: (ev) => { ev.stopPropagation(); menu.hidden = !menu.hidden; menuBtn.setAttribute('aria-expanded', String(!menu.hidden)); } },
    icon('down', 16), 'Descargar');
    return el('div', { class: 'actions' },
      actaBtnSlot,
      el('button', { class: 'btn', type: 'button', onclick: () => copyText(e) }, icon('copy', 16), 'Copiar'),
      el('div', { class: 'menu' }, menuBtn, menu),
      el('button', { class: 'btn', type: 'button', onclick: () => startEdit(titleBox) }, icon('edit', 16), 'Editar'),
      el('button', { class: 'btn btn-danger', type: 'button', onclick: () => remove(e) }, icon('trash', 16), 'Borrar'));
  }

  function exportLink(e, fmt, label, hint) {
    return el('a', { href: `/api/transcripciones/${e.id}/exportar?formato=${fmt}`, download: '' }, label, el('small', {}, hint));
  }

  function seek(i) {
    if (!audio) return;
    audio.currentTime = state.detail.segmentos[i].inicio;
    audio.play().catch(() => { /* el navegador puede bloquear la reproducción */ });
    highlight(audio.currentTime, true);
  }

  function highlight(t, force) {
    const segs = state.detail.segmentos;
    let lo = 0, hi = segs.length - 1, found = -1;
    while (lo <= hi) {                      // búsqueda binaria del fragmento actual
      const mid = (lo + hi) >> 1;
      if (segs[mid].inicio <= t + 0.05) { found = mid; lo = mid + 1; } else hi = mid - 1;
    }
    if (found === current && !force) return;
    if (current >= 0 && segEls[current]) segEls[current].row.classList.remove('current');
    current = found;
    if (found < 0) return;
    const row = segEls[found].row;
    row.classList.add('current');
    if (follow && !state.editing && !audio.paused) {
      const r = row.getBoundingClientRect();
      if (r.top < 140 || r.bottom > window.innerHeight - 40) row.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }
  }

  async function copyText(e) {
    const text = state.detail.segmentos.map((s) => s.texto).filter(Boolean).join('\n');
    try {
      await navigator.clipboard.writeText(text);
    } catch (err) {
      const ta = el('textarea', { style: 'position:fixed;opacity:0' }, text);
      document.body.append(ta); ta.select(); document.execCommand('copy'); ta.remove();
    }
    toast('Texto copiado al portapapeles');
  }

  function startEdit(titleBox) {
    if (state.editing) return;
    state.editing = true;
    const e = state.detail;
    const titleInput = el('input', { class: 'field title-input', value: e.nombre, 'aria-label': 'Nombre', oninput: () => { state.dirty = true; } });
    titleBox.querySelector('h1').replaceWith(titleInput);
    document.getElementById('transcript').classList.add('editing');
    for (const { text } of segEls) {
      text.contentEditable = 'true';
      text.spellcheck = true;
      text.addEventListener('input', markDirty);
      text.addEventListener('keydown', noEnter);
      text.addEventListener('paste', plainPaste);
    }
    const save = el('button', { class: 'btn btn-primary', type: 'button', onclick: async () => {
      save.disabled = true;
      try {
        state.detail = await api(`/api/transcripciones/${e.id}`, {
          method: 'PUT', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ nombre: titleInput.value, segmentos: segEls.map(({ text }) => text.innerText) }),
        });
        const t = audio ? audio.currentTime : 0;
        render();
        if (audio && t) audio.currentTime = t;
        toast('Cambios guardados');
        poll();
      } catch (err) { save.disabled = false; toast(err.message); }
    } }, icon('check', 16), 'Guardar cambios');
    const cancel = el('button', { class: 'btn', type: 'button', onclick: () => {
      if (state.dirty && !confirm('¿Descartar los cambios sin guardar?')) return;
      render();
    } }, 'Cancelar');
    document.getElementById('edit-slot').replaceChildren(el('div', { class: 'edit-bar' },
      el('span', {}, 'Modo edición: pulsa en cualquier frase para corregirla. La hora de cada frase se mantiene.'),
      el('div', { class: 'actions' }, cancel, save)));
    if (segEls[0]) segEls[0].text.focus();
  }

  function markDirty() { state.dirty = true; }
  function noEnter(ev) { if (ev.key === 'Enter') ev.preventDefault(); }
  function plainPaste(ev) {
    ev.preventDefault();
    const text = (ev.clipboardData || window.clipboardData).getData('text').replace(/\s+/g, ' ');
    document.execCommand('insertText', false, text);
  }

  async function remove(e) {
    const msg = e.estado === 'en_cola'
      ? `¿Cancelar la transcripción de «${e.nombre}»?`
      : `¿Borrar «${e.nombre}»?\n\nSe borrarán el audio, el texto y su .txt de la carpeta transcripciones. No se puede deshacer.`;
    if (!confirm(msg)) return;
    try {
      await api(`/api/transcripciones/${e.id}`, { method: 'DELETE' });
      state.entries = state.entries.filter((x) => x.id !== e.id);
      state.dirty = false;
      toast(e.estado === 'en_cola' ? 'Transcripción cancelada' : 'Transcripción borrada');
      skipHashCheck = true;
      location.hash = '#/historial';
    } catch (err) { toast(err.message); }
  }

  function update() {
    // Solo se repinta mientras está en curso; una vez lista no se toca (reproductor/edición)
    const e = state.entries.find((x) => x.id === id);
    if (!e || !state.detail) return;
    if (rendered === 'lista') {
      // Solo cambia la parte del acta (el formulario abierto no se toca mientras no haya novedades)
      const changed = e.acta !== state.detail.acta || e.acta_estado !== state.detail.acta_estado;
      for (const k of ['acta', 'acta_estado', 'acta_error', 'acta_segundos', 'acta_estimado', 'acta_posicion']) state.detail[k] = e[k];
      if (changed || actaBusy(e)) paintActa();
      return;
    }
    if (e.estado === 'lista') { load(); return; }
    Object.assign(state.detail, e);
    const card = body.querySelector('.status-card');
    if (card) card.replaceWith(statusCard(state.detail));
  }

  load();
  return { name: 'detalle', update, cleanup: () => { if (audio) audio.pause(); } };
}

// --- Vista: Acta de reunión (generada por el flujo de n8n con Ollama) -----------

function viewActa(root, id) {
  root.append(el('a', { class: 'back', href: `#/t/${id}` }, icon('back', 16), 'Transcripción'));
  const body = el('div', {}, el('p', { class: 'empty' }, 'Cargando…'));
  root.append(body);
  let current = null;        // acta mostrada
  let notionAsk = false;     // formulario abierto: a quién avisar (+ el enlace de la página, si hace falta)
  let notionNeedsLink = false; // pedir el enlace (solo la primera vez o si falla el acceso)
  let notionLinkDraft = '';
  let notionBusy = false;
  let notionError = '';
  let notionPeople = null;   // miembros del espacio de Notion (null = cargando)
  let notionPeopleError = '';
  let notionChosen = new Set(); // ids de las personas marcadas (empieza con las de la última vez)
  const notionBtnSlot = el('span', { class: 'slot' });
  const notionSlot = el('div', { class: 'slot' });
  let currentEntry = null;
  let mailOpen = false;
  let mailBusy = false;
  let mailError = '';
  let mailDraft = null;      // { de, para }: lo escrito en el formulario (empieza con lo de la última vez)
  const mailSlot = el('div', { class: 'slot' });

  async function load() {
    try {
      const [entry, acta] = await Promise.all([api(`/api/transcripciones/${id}`), api(`/api/transcripciones/${id}/acta`)]);
      render(entry, acta);
    } catch (err) {
      body.replaceChildren(el('div', { class: 'empty card' }, icon('inbox', 36),
        el('p', {}, 'Esta transcripción no tiene acta o se ha borrado.'),
        el('div', { class: 'actions', style: 'justify-content:center' },
          el('a', { class: 'btn', href: `#/t/${id}` }, 'Volver a la transcripción'),
          el('a', { class: 'btn btn-primary', href: `#/t/${id}/crear-acta` }, icon('spark', 16), 'Crear acta'))));
    }
  }

  function render(entry, acta) {
    current = acta;
    currentEntry = entry;
    paintNotion();
    paintMail();
    const exportUrl = (fmt) => `/api/transcripciones/${id}/acta/exportar?formato=${fmt}`;
    const head = el('div', { class: 'detail-head' },
      el('div', { class: 'detail-title' },
        el('span', { class: 'chip acta' }, icon('acta', 13), 'Acta de reunión'),
        el('h1', { style: 'margin-top:8px' }, acta.titulo),
        el('div', { class: 'item-meta', style: 'margin-top:6px' },
          el('span', {}, icon('cal', 14), dateFmt.format(new Date(acta.creado))),
          entry.duracion ? el('span', {}, icon('clock', 14), fmtDuration(entry.duracion)) : null,
          el('span', {}, icon('file', 14), entry.archivo_original))),
      el('div', { class: 'actions' },
        el('a', { class: 'btn btn-primary', href: exportUrl('docx'), download: '' }, icon('down', 16), 'Descargar Word'),
        el('a', { class: 'btn', href: exportUrl('md'), download: '' }, icon('down', 16), 'Markdown (.md)'),
        el('button', { class: 'btn', type: 'button', onclick: () => copyActa(exportUrl('md')) }, icon('copy', 16), 'Copiar'),
        notionBtnSlot,
        el('button', { class: 'btn', type: 'button', onclick: openMail }, icon('mail', 16), 'Enviar por correo')));

    const section = (title, ...content) => el('section', { class: 'acta-section' }, el('h2', {}, title), ...content);
    const bullets = (values, empty) => (values.length
      ? el('ul', {}, values.map((v) => el('li', {}, v)))
      : el('p', { class: 'muted' }, empty));

    const tasks = acta.tareas.length
      ? el('div', { class: 'table-wrap' }, el('table', { class: 'tasks' },
        el('thead', {}, el('tr', {}, el('th', {}, 'Tarea'), el('th', {}, 'Responsable'), el('th', {}, 'Fecha límite'))),
        el('tbody', {}, acta.tareas.map((t) => el('tr', {},
          el('td', {}, t.tarea),
          el('td', {}, t.responsable === 'Sin asignar' ? el('span', { class: 'muted' }, t.responsable) : t.responsable),
          el('td', {}, t.fecha_limite === 'Sin fecha' ? el('span', { class: 'muted' }, t.fecha_limite) : t.fecha_limite))))))
      : el('p', { class: 'muted' }, 'No hay tareas pendientes.');

    body.replaceChildren(head, notionSlot, mailSlot,
      el('div', { class: 'card acta' },
        section('Participantes', el('p', {}, acta.participantes.join(', ') || el('span', { class: 'muted' }, 'No identificados'))),
        section('Resumen ejecutivo', el('p', {}, acta.resumen_ejecutivo)),
        section('Temas tratados', acta.bloques.length
          ? el('ol', {}, acta.bloques.map((b) => el('li', {}, el('strong', {}, b.tema), el('div', {}, b.resumen))))
          : el('p', { class: 'muted' }, 'Sin temas.')),
        section('Puntos clave', bullets(acta.puntos_clave, 'Ninguno.')),
        section('Decisiones', bullets(acta.decisiones, 'No se tomaron decisiones explícitas.')),
        section('Tareas pendientes', tasks)),
      el('p', { class: 'notice' }, icon('info', 16),
        el('span', {}, 'Borrador redactado por una IA local',
          acta.segundos_ia ? ` en ${fmtDuration(acta.segundos_ia)}` : '',
          '. Revísalo antes de enviarlo: puede equivocarse, sobre todo al asignar responsables. La transcripción completa va incluida en el Word y en el .md.')));
  }

  // Notion: se envía con un botón, después de revisar el acta. n8n crea la página (flujo «Enviar acta a Notion»)
  function paintNotion() {
    notionBtnSlot.replaceChildren(current.notion_url
      ? el('a', { class: 'btn', href: current.notion_url, target: '_blank', rel: 'noopener' }, icon('notion', 16), 'Abrir en Notion')
      : el('button', { class: 'btn', type: 'button', disabled: notionBusy, onclick: startNotion }, icon('notion', 16), notionBusy ? 'Enviando…' : 'Enviar a Notion'));
    const parts = [];
    if (notionError) parts.push(el('div', { class: 'acta-error' }, icon('info', 16), el('span', {}, notionError)));
    if (notionBusy) parts.push(el('p', { class: 'notice' }, icon('notion', 16), el('span', {}, 'Enviando el acta a Notion…')));
    else if (notionAsk) parts.push(notionForm());
    else if (current.notion_url) {
      const avisados = current.notion_avisados || [];
      parts.push(el('p', { class: 'muted small notion-sent' }, `Enviada a Notion: ${fmtWhen(current.notion_enviado).toLowerCase()}`,
        avisados.length ? `, con aviso a ${avisados.join(', ')}. ` : '. ',
        el('button', { class: 'link-btn', type: 'button', title: 'Crea otra página en Notion con esta acta', onclick: startNotion }, 'Enviar otra copia')));
    }
    notionSlot.replaceChildren(...parts);
  }

  // Avisar: las personas marcadas se mencionan (@nombre) al principio de la página y Notion les envía una notificación
  function notionForm() {
    const link = notionNeedsLink ? el('input', { class: 'field', id: 'notion-pagina', placeholder: 'https://www.notion.so/…', autocomplete: 'off',
      value: notionLinkDraft, oninput: (ev) => { notionLinkDraft = ev.target.value; },
      onkeydown: (ev) => { if (ev.key === 'Enter') submit(); } }) : null;
    const submit = () => {
      if (link && !link.value.trim()) return link.focus();
      const avisar = (notionPeople || []).filter((p) => notionChosen.has(p.id));
      sendNotion(link ? link.value : '', avisar);
    };
    if (link && !notionLinkDraft) setTimeout(() => link.focus(), 0);

    let people;
    if (notionPeopleError) people = el('p', { class: 'muted small', style: 'margin:0' }, notionPeopleError, ' Puedes enviarla igualmente, sin aviso.');
    else if (!notionPeople) people = el('p', { class: 'muted small', style: 'margin:0' }, 'Cargando los miembros de Notion…');
    else if (!notionPeople.length) people = el('p', { class: 'muted small', style: 'margin:0' }, 'No hay más miembros en tu espacio de Notion.');
    else {
      people = el('div', { class: 'people' }, notionPeople.map((p) => el('label', { class: 'person' },
        el('input', { type: 'checkbox', checked: notionChosen.has(p.id),
          onchange: (ev) => { if (ev.target.checked) notionChosen.add(p.id); else notionChosen.delete(p.id); } }),
        el('span', {}, p.nombre))));
    }

    return el('div', { class: 'card acta-form' },
      link ? el('div', {}, el('strong', {}, '¿En qué página de Notion se guardan las actas?'),
        el('p', { class: 'muted small', style: 'margin:4px 0 0' },
          'Pega el enlace de la página (en Notion: Compartir → Copiar enlace). La página tiene que tener conectada tu integración (··· → Conexiones). ',
          'Solo se pide la primera vez: dentro se crea una tabla «Actas» con todas las que envíes.')) : null,
      link ? el('label', { class: 'notion-field', for: 'notion-pagina' }, 'Enlace de la página', link) : null,
      el('div', {}, el('strong', {}, '¿A quién avisamos?'),
        el('p', { class: 'muted small', style: 'margin:4px 0 0' },
          'Se les menciona en el acta y Notion les envía una notificación. Tienen que tener acceso a la página.')),
      people,
      el('div', { class: 'actions' },
        el('button', { class: 'btn', type: 'button', onclick: () => { notionAsk = false; notionError = ''; paintNotion(); } }, 'Cancelar'),
        el('button', { class: 'btn btn-primary', type: 'button', onclick: submit }, icon('notion', 16), 'Enviar a Notion')));
  }

  async function startNotion() {
    notionError = '';
    try {
      const config = await api('/api/notion');
      notionNeedsLink = !config.configurado;
      if (!notionAsk) notionChosen = new Set(config.avisar);
    } catch (err) { notionNeedsLink = false; }
    notionAsk = true;
    paintNotion();
    loadPeople();
  }

  async function loadPeople() {
    if (notionPeople) return;
    notionPeopleError = '';
    try { notionPeople = (await api('/api/notion/usuarios')).personas; } catch (err) { notionPeopleError = err.message; }
    if (notionAsk && !notionBusy) paintNotion();
  }

  async function sendNotion(pagina, avisar) {
    notionBusy = true;
    notionError = '';
    paintNotion();
    try {
      const { url, avisados } = await api(`/api/transcripciones/${id}/acta/notion`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ pagina, avisar }),
      });
      Object.assign(current, { notion_url: url, notion_enviado: new Date().toISOString(), notion_avisados: avisados });
      notionAsk = false;
      toast(avisados.length ? `Acta enviada a Notion con aviso a ${avisados.length === 1 ? avisados[0] : avisados.length + ' personas'}` : 'Acta enviada a Notion');
    } catch (err) {
      notionError = err.message;
      if (pagina || /acceso|enlace/.test(err.message)) notionNeedsLink = true;  // dejar cambiar la página
    }
    notionBusy = false;
    paintNotion();
  }

  // Correo: lo envía n8n (flujo «Enviar acta por correo») con el resumen en el cuerpo y el Word adjunto
  async function openMail() {
    if (mailBusy) return;
    if (!mailDraft) {
      try { mailDraft = await api('/api/correo'); } catch (err) { mailDraft = { de: '', para: '' }; }
    }
    mailOpen = true;
    mailError = '';
    paintMail();
  }

  function paintMail() {
    const parts = [];
    if (mailError) parts.push(el('div', { class: 'acta-error' }, icon('info', 16), el('span', {}, mailError)));
    if (mailBusy) parts.push(el('p', { class: 'notice' }, icon('mail', 16), el('span', {}, 'Enviando el correo…')));
    else if (mailOpen) parts.push(mailForm());
    else if (current.correo_enviado) {
      parts.push(el('p', { class: 'muted small notion-sent' },
        `Enviada por correo a ${current.correo_para.join(', ')}: ${fmtWhen(current.correo_enviado).toLowerCase()}.`));
    }
    mailSlot.replaceChildren(...parts);
  }

  function mailForm() {
    const field = (key, attrs) => el('input', { class: 'field', value: mailDraft[key], autocomplete: 'email', ...attrs,
      oninput: (ev) => { mailDraft[key] = ev.target.value; } });
    const to = field('para', { id: 'correo-para', placeholder: 'ana@empresa.com, luis@empresa.com' });
    const from = field('de', { id: 'correo-de', type: 'email', placeholder: 'tu.correo@gmail.com' });
    setTimeout(() => (mailDraft.para ? from : to).focus(), 0);
    return el('div', { class: 'card acta-form' },
      el('div', {}, el('strong', {}, 'Enviar el acta por correo'),
        el('p', { class: 'muted small', style: 'margin:4px 0 0' },
          'El correo lleva el resumen, las decisiones y las tareas, y el acta completa en Word. ',
          current.notion_url ? 'Incluye el enlace de Notion.' : 'Si antes la envías a Notion, incluirá también el enlace.')),
      el('div', { class: 'acta-fields' },
        el('label', { for: 'correo-para' }, 'Para ', el('span', { class: 'muted' }, '(separados por comas)'), to),
        el('label', { for: 'correo-de' }, 'Tu correo ', el('span', { class: 'muted' }, '(el de la credencial de n8n)'), from)),
      el('div', { class: 'actions' },
        el('button', { class: 'btn', type: 'button', onclick: () => { mailOpen = false; mailError = ''; paintMail(); } }, 'Cancelar'),
        el('button', { class: 'btn btn-primary', type: 'button', onclick: sendMail }, icon('mail', 16), 'Enviar')));
  }

  async function sendMail() {
    mailBusy = true;
    mailError = '';
    paintMail();
    try {
      const { para } = await api(`/api/transcripciones/${id}/acta/correo`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...mailDraft, fecha: dayFmt.format(new Date(currentEntry.creado)) }),
      });
      Object.assign(current, { correo_enviado: new Date().toISOString(), correo_para: para });
      mailOpen = false;
      toast(`Acta enviada por correo a ${para.length === 1 ? para[0] : para.length + ' personas'}`);
    } catch (err) { mailError = err.message; }
    mailBusy = false;
    paintMail();
  }

  async function copyActa(url) {
    try {
      const text = await (await fetch(url)).text();
      await navigator.clipboard.writeText(text);
      toast('Acta copiada al portapapeles');
    } catch (err) { toast('No se pudo copiar el acta'); }
  }

  load();
  return { name: 'acta' };
}

// --- Navegación -----------------------------------------------------------------

let lastHash = location.hash;
function route() {
  if (state.dirty && !skipHashCheck) {
    if (!confirm('Tienes cambios sin guardar. ¿Salir sin guardarlos?')) {
      skipHashCheck = true;
      location.hash = lastHash;
      return;
    }
  }
  if (skipHashCheck && location.hash === lastHash) { skipHashCheck = false; return; }
  skipHashCheck = false;
  state.dirty = false;
  state.editing = false;
  lastHash = location.hash;

  if (view && view.cleanup) view.cleanup();
  const root = document.getElementById('app');
  root.replaceChildren();
  window.scrollTo(0, 0);
  const hash = location.hash.replace(/^#\/?/, '');
  const [name, id, sub] = hash.split('/');
  if (name === 't' && id && sub === 'acta') view = viewActa(root, id);
  else if (name === 't' && id && sub === 'crear-acta') {
    // Abre el formulario del acta y deja la dirección normal (al recargar no vuelve a abrirse)
    history.replaceState(null, '', `#/t/${id}`);
    lastHash = location.hash;
    view = viewDetail(root, id, true);
  } else if (name === 't' && id) view = viewDetail(root, id);
  else if (name === 'historial') view = viewHistory(root);
  else view = viewTranscribe(root);

  const tab = view.name === 'detalle' || view.name === 'acta' ? 'historial' : view.name;
  document.querySelectorAll('.tab').forEach((a) => {
    if (a.dataset.tab === tab) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
}

// --- Tema claro / oscuro ----------------------------------------------------------

function effectiveTheme() {
  return document.documentElement.dataset.theme || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
}
function paintThemeButton() {
  const btn = document.getElementById('theme-btn');
  btn.replaceChildren(icon(effectiveTheme() === 'dark' ? 'sun' : 'moon'));
}
document.getElementById('theme-btn').addEventListener('click', () => {
  const next = effectiveTheme() === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem('tema', next); } catch (e) { /* */ }
  paintThemeButton();
});

// Cierra los menús desplegables al pulsar fuera
document.addEventListener('click', () => {
  document.querySelectorAll('.menu-list').forEach((m) => { m.hidden = true; });
  document.querySelectorAll('[aria-haspopup]').forEach((b) => b.setAttribute('aria-expanded', 'false'));
});

window.addEventListener('hashchange', route);
paintThemeButton();
route();
poll();
