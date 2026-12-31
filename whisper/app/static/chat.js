// Transcriptor — chats y grupos. Usa las utilidades de app.js (el, icon, api, toast, sendJson...).
'use strict';

const chat = { list: [], loaded: false, timer: null };
const MAX_FILE_MB = 100;

const chatUrl = (id, rest = '') => `/api/chat/${id}${rest}`;
const isGroup = (c) => c.tipo === 'grupo';
const people = (n) => `${n} ${n === 1 ? 'persona' : 'personas'}`;

function fmtBytes(n) {
  return n >= 1048576 ? `${(n / 1048576).toFixed(1).replace('.', ',')} MB` : `${Math.max(1, Math.round(n / 1024))} KB`;
}

// Texto con los enlaces pulsables (siempre como texto, nunca como HTML)
function linkify(text) {
  return text.split(/(https?:\/\/[^\s<>"]+)/).map((part, i) => (i % 2
    ? el('a', { href: part, target: '_blank', rel: 'noopener noreferrer' }, part) : part));
}

function lastText(m) {
  if (!m) return '';
  const what = m.texto || (m.compartida ? `Transcripción: ${m.compartida.nombre}`
    : m.archivo ? ({ image: 'Imagen', audio: 'Audio', video: 'Vídeo' }[m.archivo.clase] || m.archivo.nombre) : '');
  if (!m.autor) return what;
  return `${m.autor.id === state.user.id ? 'Tú' : m.autor.nombre}: ${what}`;
}

// --- Sondeo ---------------------------------------------------------------------

async function pollChat() {
  clearTimeout(chat.timer);
  try {
    const before = new Map(chat.list.map((c) => [c.id, c]));
    const list = await api('/api/chat');
    for (const c of chat.loaded ? list : []) {
      const old = before.get(c.id);
      if (view && view.chatId === c.id && !document.hidden) continue;
      if (c.sin_leer > (old ? old.sin_leer : 0)) {
        toast(`Mensaje nuevo en «${c.nombre}»`);
        // El aviso no lleva el texto del mensaje: se ve en la pantalla de bloqueo
        notify(isGroup(c) ? `Mensaje nuevo en «${c.nombre}»` : `Mensaje nuevo de ${c.nombre}`,
          c.sin_leer > 1 ? `${c.sin_leer} mensajes sin leer` : 'Abre el chat para leerlo', `#/c/${c.id}`, `chat-${c.id}`);
      }
      else if (c.estado === 'invitado' && !old) toast(isGroup(c) ? `Te han invitado al grupo «${c.nombre}»` : `${c.nombre} quiere chatear contigo`);
    }
    chat.list = list;
    chat.loaded = true;
    for (const [tab, type] of [['chat', 'directo'], ['grupos', 'grupo']]) {
      const n = list.filter((c) => c.tipo === type).reduce((sum, c) => sum + c.sin_leer + c.por_aprobar + (c.estado === 'invitado' ? 1 : 0), 0);
      const badge = document.getElementById(`${tab}-count`);
      badge.textContent = n > 99 ? '99+' : n;
      badge.hidden = !n;
    }
    if (view && view.chatUpdate) await view.chatUpdate();
  } catch (err) {
    console.warn(err);
  }
  clearTimeout(chat.timer);
  chat.timer = setTimeout(pollChat, document.hidden ? 15000 : view && view.chatUpdate ? 2500 : 8000);
}

// Ejecuta una acción del servidor, avisa si falla y actualiza la pantalla
async function chatAction(path, options, done) {
  try {
    const result = await api(path, options);
    if (done) done(result);
  } catch (err) { toast(err.message); }
  pollChat();
}

// --- Vistas: lista de chats y lista de grupos -------------------------------------

function inlineForm(label, placeholder, button, submit) {
  const input = el('input', { class: 'field', placeholder, 'aria-label': label, required: true, maxlength: 60, autocapitalize: 'none', autocomplete: 'off' });
  return el('form', { class: 'form-row chat-start', onsubmit: (ev) => { ev.preventDefault(); submit(input.value.trim(), () => { input.value = ''; }); } },
    label, el('div', { class: 'chat-start-line' }, input, el('button', { class: 'btn btn-primary', type: 'submit' }, button)));
}

function viewChats(root, type) {
  const groups = type === 'grupo';
  const list = el('div', { class: 'list' });
  let painted = '';
  root.append(
    el('div', { class: 'page-head' }, el('div', {}, el('h1', {}, groups ? 'Grupos' : 'Chat'),
      el('p', { class: 'muted' }, groups ? 'Conversaciones con varias personas. Los administradores deciden quién entra.'
        : 'Conversaciones privadas entre dos personas, con mensajes, audios, imágenes y archivos.'))),
    el('section', { class: 'card' },
      groups
        ? el('div', { class: 'chat-forms' },
          inlineForm('Crear un grupo', 'Nombre del grupo', 'Crear', (nombre) =>
            chatAction('/api/chat/grupos', sendJson('POST', { nombre }), ({ id }) => { location.hash = `#/c/${id}/grupo`; })),
          inlineForm('Entrar con un código', 'Código del grupo', 'Pedir entrar', (codigo, clear) =>
            chatAction('/api/chat/unirse', sendJson('POST', { codigo }), (r) => {
              clear();
              toast(r.estado === 'activo' ? `Ya estás en «${r.nombre}»` : 'Solicitud enviada. Un administrador del grupo tiene que aceptarte');
            })))
        : el('div', { class: 'chat-forms' },
          inlineForm('Enviar una solicitud de chat', 'Nombre de usuario', 'Enviar', (usuario, clear) =>
            chatAction('/api/chat/directo', sendJson('POST', { usuario }), (r) => {
              clear();
              if (r.estado === 'activo') location.hash = `#/c/${r.id}`; else toast('Solicitud enviada. Podréis hablar cuando la acepte');
            })),
          el('p', { class: 'muted small' }, 'Tu nombre de usuario es ', el('strong', {}, state.user.usuario), '. Dáselo a quien quiera escribirte.'))),
    list);

  const button = (text, cls, onclick) => el('button', { class: `btn btn-sm ${cls}`, type: 'button', onclick }, text);
  const removeIt = (c) => () => chatAction(chatUrl(c.id), { method: 'DELETE' });

  function row(c) {
    const invited = c.estado === 'invitado';
    const waiting = c.estado === 'solicitado' || (!groups && c.otro.estado === 'invitado');
    let text = lastText(c.ultimo) || (groups ? people(c.miembros) : 'Todavía no hay mensajes');
    if (invited) text = groups ? `${c.invitado_por.nombre} te invita a este grupo` : `${c.otro.usuario} quiere chatear contigo`;
    else if (c.estado === 'solicitado') text = 'Falta que un administrador del grupo te acepte';
    else if (waiting) text = `Falta que ${c.otro.usuario} acepte tu solicitud`;
    const open = c.estado === 'activo' && !waiting;
    return el(open ? 'a' : 'div', { class: 'item', href: open ? `#/c/${c.id}` : null },
      el('span', { class: 'item-icon' }, icon(groups ? 'users' : 'user')),
      el('div', { class: 'item-main' },
        el('div', { class: 'item-title' }, c.nombre),
        el('div', { class: 'item-preview' }, text)),
      el('div', { class: 'item-side' },
        invited ? [button('Aceptar', 'btn-primary', () => chatAction(chatUrl(c.id, '/aceptar'), { method: 'POST' }, () => { location.hash = `#/c/${c.id}`; })),
          button('Rechazar', 'btn-danger', removeIt(c))] : null,
        waiting ? button('Cancelar solicitud', '', removeIt(c)) : null,
        c.por_aprobar ? el('span', { class: 'chip wait' }, `${c.por_aprobar} por aceptar`) : null,
        c.sin_leer ? el('span', { class: 'chip run' }, `${c.sin_leer} sin leer`) : null,
        open ? el('span', { class: 'muted small' }, fmtWhen(c.fecha)) : null));
  }

  function chatUpdate() {
    const items = chat.list.filter((c) => c.tipo === type);
    const now = JSON.stringify([chat.loaded, items]);
    if (now === painted) return;       // sin cambios: no se repinta (no se pierde el foco)
    painted = now;
    if (!chat.loaded) { list.replaceChildren(el('p', { class: 'empty' }, 'Cargando…')); return; }
    if (!items.length) {
      list.replaceChildren(el('div', { class: 'empty card' }, icon(groups ? 'users' : 'chat', 36),
        el('p', {}, groups ? 'Todavía no estás en ningún grupo.' : 'Todavía no tienes chats.')));
      return;
    }
    const section = (title, rows) => (rows.length ? [el('div', { class: 'group-label' }, title), ...rows.map(row)] : []);
    list.replaceChildren(
      ...section(groups ? 'Invitaciones' : 'Solicitudes', items.filter((c) => c.estado === 'invitado')),
      ...section(groups ? 'Tus grupos' : 'Tus chats', items.filter((c) => c.estado !== 'invitado')));
  }

  chatUpdate();
  return { name: groups ? 'grupos' : 'chat', chatUpdate };
}

// --- Vista: conversación ------------------------------------------------------------

function viewConversation(root, id) {
  let info = null, paintedHead = '';
  let lastId = 0, firstId = 0, readId = 0, lastDay = '';
  let closed = false, loading = null, recorder = null, sending = false, files = [];

  // Icono que solo se ve en el móvil, donde sustituye a la etiqueta del botón
  const btnIcon = (name) => { const s = icon(name, 18); s.removeAttribute('style'); s.className = 'btn-icon'; return s; };
  const iconButton = (name, label, onclick) => el('button', { class: 'icon-btn', type: 'button', title: label, 'aria-label': label, onclick }, icon(name));
  const title = el('h1', { class: 'item-title' }, '…');
  const subtitle = el('div', { class: 'muted small' });
  const options = el('div', { class: 'account-actions' });
  const back = el('a', { class: 'icon-btn', href: '#/chat', title: 'Volver', 'aria-label': 'Volver' }, icon('back'));
  const older = el('button', { class: 'btn btn-sm chat-older', type: 'button', hidden: true, onclick: loadOlder }, 'Ver mensajes anteriores');
  const pane = el('div', { class: 'chat-pane', role: 'log', 'aria-label': 'Mensajes', tabindex: 0 }, older);
  const picker = el('input', { type: 'file', multiple: true, hidden: true, onchange: () => { addChatFiles(picker.files); picker.value = ''; } });
  const tray = el('div', { class: 'chat-tray', hidden: true });
  const text = el('textarea', {
    class: 'field', rows: 1, maxlength: 4000, placeholder: 'Escribe un mensaje', 'aria-label': 'Mensaje',
    oninput: grow,
    // Intro envía (en el móvil hace un salto de línea, como es habitual)
    onkeydown: (ev) => { if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing && !matchMedia('(pointer: coarse)').matches) { ev.preventDefault(); send(); } },
    onpaste: (ev) => { if (ev.clipboardData.files.length) { ev.preventDefault(); addChatFiles(ev.clipboardData.files); } },
  });
  const mic = iconButton('mic', 'Grabar nota de voz', record);
  mic.hidden = !(navigator.mediaDevices && window.MediaRecorder);   // el navegador solo deja grabar en localhost o con HTTPS
  // En el móvil solo el icono (la etiqueta se oculta), para que quepa la caja de texto
  const sendBtn = el('button', { class: 'btn btn-primary chat-send', type: 'submit', title: 'Enviar', 'aria-label': 'Enviar' },
    btnIcon('send'), el('span', { class: 'btn-label' }, 'Enviar'));
  const composer = el('form', { class: 'chat-composer', hidden: true, onsubmit: (ev) => { ev.preventDefault(); send(); } },
    picker, iconButton('clip', 'Adjuntar archivos', () => picker.click()), mic, text, sendBtn);
  const notice = el('p', { class: 'muted small chat-closed', hidden: true });

  const card = el('section', {
    class: 'card chat-card',
    ondragover: (ev) => { ev.preventDefault(); card.classList.add('over'); },
    ondragleave: () => card.classList.remove('over'),
    ondrop: (ev) => { ev.preventDefault(); card.classList.remove('over'); if (!composer.hidden) addChatFiles(ev.dataTransfer.files); },
  },
  el('div', { class: 'chat-head' }, back, el('div', { class: 'item-main grow' }, title, subtitle), options),
  pane, tray, composer, notice);
  root.append(card);

  function grow() {
    text.style.height = 'auto';
    text.style.height = `${Math.min(text.scrollHeight + 2, 140)}px`;
  }

  function leave() {
    if (confirm(`¿Salir del chat con ${info.nombre}? Dejarás de ver sus mensajes.`)) {
      chatAction(chatUrl(id), { method: 'DELETE' }, () => { location.hash = '#/chat'; });
    }
  }

  function paintHead() {
    const group = isGroup(info);
    title.textContent = info.nombre;
    back.setAttribute('href', group ? '#/grupos' : '#/chat');
    document.querySelectorAll('.tab').forEach((a) => {
      if (a.dataset.tab === (group ? 'grupos' : 'chat')) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
    });
    const open = group || info.otro.estado === 'activo';
    subtitle.textContent = group ? people(info.miembros) : info.otro.usuario;
    const callable = canCall() && (group ? info.miembros > 1 : open);
    // Con icono y etiqueta: en el móvil queda solo el icono, para que se lea el nombre de la conversación
    const pending = group && info.por_aprobar;
    const groupLabel = pending ? `Grupo · ${info.por_aprobar} por aceptar` : 'Ver grupo';
    options.replaceChildren(
      callable ? iconButton('phone', 'Llamada de voz', () => startCall(id, 'audio')) : '',
      callable ? iconButton('video', 'Videollamada', () => startCall(id, 'video')) : '',
      group
      ? el('a', { class: 'btn btn-sm head-btn', href: `#/c/${id}/grupo`, title: groupLabel, 'aria-label': groupLabel },
        btnIcon('users'), el('span', { class: 'btn-label' }, groupLabel),
        pending ? el('span', { class: 'head-btn-count', 'aria-hidden': 'true' }, info.por_aprobar) : null)
      : el('button', { class: 'btn btn-sm head-btn', type: 'button', onclick: leave, title: 'Salir del chat', 'aria-label': 'Salir del chat' },
        btnIcon('logout'), el('span', { class: 'btn-label' }, 'Salir del chat')));
    composer.hidden = !open;
    notice.hidden = open;
    if (!open) {
      notice.textContent = info.otro.estado === 'invitado' ? `Podréis hablar cuando ${info.otro.usuario} acepte tu solicitud.`
        : `${info.otro.usuario} no está en este chat. Para hablar, envíale otra solicitud desde «Chat».`;
    }
  }

  // --- Mensajes ---

  function attachment(m) {
    const a = m.archivo, url = chatUrl(id, `/archivos/${m.id}`);
    const download = el('a', { class: 'chat-file', href: `${url}?descargar=true`, download: a.nombre, title: 'Descargar' },
      icon('down', 16), el('span', { class: 'chat-file-name' }, a.nombre), el('span', { class: 'small' }, fmtBytes(a.bytes)));
    const stick = () => { if (pane.dataset.bottom) toBottom(); };   // al cargar la imagen cambia la altura
    if (a.clase === 'image') return el('a', { href: url, target: '_blank', rel: 'noopener' }, el('img', { class: 'chat-media', src: url, alt: a.nombre, onload: stick }));
    if (a.clase === 'audio') return [el('audio', { class: 'chat-audio', controls: true, preload: 'metadata', src: url }), download];
    if (a.clase === 'video') return [el('video', { class: 'chat-media', controls: true, preload: 'metadata', src: url, onloadedmetadata: stick }), download];
    return download;
  }

  function bubble(m) {
    if (!m.autor) return el('div', { class: 'chat-notice' }, m.texto);
    const mine = m.autor.id === state.user.id;
    return el('div', { class: `bubble${mine ? ' mine' : ''}` },
      !mine && isGroup(info) ? el('div', { class: 'bubble-author' }, m.autor.nombre) : null,
      m.archivo ? attachment(m) : null,
      m.compartida ? sharedCard(m.compartida) : null,
      m.texto ? el('div', { class: 'bubble-text' }, linkify(m.texto)) : null,
      el('time', { datetime: m.creado }, timeFmt.format(new Date(m.creado))));
  }

  // Una transcripción compartida en este chat: se abre en el Transcriptor (si se deja de compartir, ya no se ve)
  function sharedCard(t) {
    return el('a', { class: 'shared-card', href: `#/t/${t.id}` },
      el('span', { class: 'item-icon' }, icon(t.acta ? 'acta' : 'file', 18)),
      el('span', { class: 'grow' }, el('span', { class: 'shared-kind' }, t.acta ? 'Transcripción y acta' : 'Transcripción'),
        el('strong', {}, t.nombre)),
      icon('back', 16));
  }

  // Mensajes con un separador cada vez que cambia el día
  function nodes(messages, previousDay) {
    const out = [];
    let day = previousDay;
    for (const m of messages) {
      const d = dayLabel(m.creado);
      if (d !== day) { out.push(el('div', { class: 'chat-day' }, d)); day = d; }
      out.push(bubble(m));
    }
    return [out, day];
  }

  function toBottom() { pane.scrollTop = pane.scrollHeight; }
  const nearBottom = () => pane.scrollHeight - pane.scrollTop - pane.clientHeight < 80;
  pane.addEventListener('scroll', () => { pane.dataset.bottom = nearBottom() ? '1' : ''; });

  function append(messages) {
    const fresh = messages.filter((m) => m.id > lastId);
    if (!fresh.length) return;
    const stay = !firstId || nearBottom() || fresh.some((m) => m.autor && m.autor.id === state.user.id);
    const [out, day] = nodes(fresh, lastDay);
    lastDay = day;
    pane.append(...out);
    lastId = fresh[fresh.length - 1].id;
    if (!firstId) firstId = fresh[0].id;
    if (stay) { pane.dataset.bottom = '1'; toBottom(); } else toast('Hay mensajes nuevos abajo');
  }

  async function loadNew() {
    if (loading) return loading;          // una sola petición a la vez
    loading = (async () => {
      const r = await api(chatUrl(id, lastId ? `/mensajes?despues=${lastId}` : '/mensajes'));
      if (closed) return;
      if (!lastId) older.hidden = !r.hay_mas;
      append(r.mensajes);
      if (lastId > readId && !document.hidden) {
        await api(chatUrl(id, '/leido'), sendJson('POST', { id: lastId }));
        readId = lastId;
      }
    })();
    try { await loading; } finally { loading = null; }
  }

  async function loadOlder() {
    older.disabled = true;
    try {
      const r = await api(chatUrl(id, `/mensajes?antes=${firstId}`));
      if (r.mensajes.length) {
        const height = pane.scrollHeight;
        const [out, day] = nodes(r.mensajes, '');
        const next = older.nextElementSibling;
        if (next && next.className === 'chat-day' && next.textContent === day) next.remove();
        older.after(...out);
        firstId = r.mensajes[0].id;
        pane.scrollTop += pane.scrollHeight - height;   // se queda donde estaba leyendo
      }
      older.hidden = !r.hay_mas;
    } catch (err) { toast(err.message); }
    older.disabled = false;
  }

  // --- Enviar ---

  function addChatFiles(list) {
    for (const f of list) {
      if (f.size > MAX_FILE_MB * 1048576) toast(`«${f.name}» es demasiado grande (máximo ${MAX_FILE_MB} MB)`); else files.push(f);
    }
    paintTray();
    text.focus();
  }

  function paintTray() {
    tray.hidden = !files.length;
    tray.replaceChildren(...files.map((f) => el('span', { class: 'chip' }, el('span', { class: 'chat-file-name' }, f.name), fmtBytes(f.size),
      el('button', { class: 'link-btn', type: 'button', disabled: sending, 'aria-label': `Quitar ${f.name}`, onclick: () => { files = files.filter((x) => x !== f); paintTray(); } }, '✕'))));
  }

  async function send() {
    const body = text.value.trim();
    if (sending || recorder || (!body && !files.length)) return;
    sending = true;
    sendBtn.disabled = true;
    sendBtn.textContent = files.length ? 'Enviando…' : 'Enviar';
    text.readOnly = true;
    paintTray();
    try {
      // Cada archivo es un mensaje; el texto acompaña al primero
      let caption = body;
      do {
        const form = new FormData();
        form.append('texto', caption);
        if (files.length) form.append('archivo', files[0]);
        await api(chatUrl(id, '/mensajes'), { method: 'POST', body: form });
        files = files.slice(1);
        if (caption) { caption = ''; text.value = ''; grow(); }
        paintTray();
      } while (files.length && !closed);
    } catch (err) { toast(err instanceof TypeError ? 'No se pudo enviar: se perdió la conexión' : err.message); }
    sending = false;
    sendBtn.disabled = false;
    sendBtn.textContent = 'Enviar';
    text.readOnly = false;
    paintTray();
    if (closed) return;
    text.focus();
    pollChat();
  }

  async function record() {
    if (recorder) { recorder.stop(); return; }
    mic.disabled = true;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const release = () => stream.getTracks().forEach((t) => t.stop());
      if (closed) { release(); return; }
      const chunks = [];
      recorder = new MediaRecorder(stream);
      recorder.ondataavailable = (ev) => chunks.push(ev.data);
      recorder.onstop = () => {
        release();
        const type = (recorder.mimeType || 'audio/webm').split(';')[0];
        recorder = null;
        mic.classList.remove('recording');
        mic.title = 'Grabar nota de voz';
        text.placeholder = 'Escribe un mensaje';
        if (closed || !chunks.length) return;
        const ext = { 'audio/mp4': 'm4a', 'audio/ogg': 'ogg' }[type] || 'webm';
        addChatFiles([new File(chunks, `Nota de voz.${ext}`, { type })]);   // se puede quitar antes de enviarla
      };
      recorder.start();
      mic.classList.add('recording');
      mic.title = 'Terminar la grabación';
      text.placeholder = 'Grabando… pulsa el micrófono para terminar';
    } catch (err) {
      recorder = null;
      toast('No se puede usar el micrófono. Revisa el permiso del navegador');
    } finally { mic.disabled = false; }
  }

  async function chatUpdate() {
    if (!chat.loaded || closed) return;
    const found = chat.list.find((c) => c.id === id);
    if (!found || found.estado !== 'activo') {
      closed = true;
      if (recorder) recorder.stop();
      card.replaceChildren(el('p', { class: 'empty' }, 'Esta conversación no existe o ya no formas parte de ella. ', el('a', { href: '#/chat' }, 'Ir a Chat')));
      return;
    }
    const now = JSON.stringify([found.nombre, found.miembros, found.por_aprobar, found.otro]);
    info = found;
    if (now !== paintedHead) { paintedHead = now; paintHead(); }
    await loadNew();
  }

  return { name: 'conversacion', chatId: id, chatUpdate, cleanup: () => { closed = true; if (recorder) recorder.stop(); } };
}

// --- Vista: datos del grupo y personas ------------------------------------------------

function viewGroup(root, id) {
  const body = el('div', {}, el('p', { class: 'empty' }, 'Cargando…'));
  root.append(el('a', { class: 'back', href: `#/c/${id}` }, icon('back', 16), 'Conversación'), body);
  let painted = '';

  const act = (path, options, done) => () => chatAction(path, options, done);
  const ask = (question, fn) => () => { if (confirm(question)) fn(); };
  const button = (text, cls, onclick) => el('button', { class: `btn btn-sm ${cls}`, type: 'button', onclick }, text);

  function personRow(p, admin) {
    const path = chatUrl(id, `/miembros/${p.id}`);
    const change = (accion) => act(path, sendJson('PUT', { accion }));
    const remove = act(path, { method: 'DELETE' });
    let actions = [];
    if (admin && p.estado === 'solicitado') actions = [button('Aceptar', 'btn-primary', change('aprobar')), button('Rechazar', 'btn-danger', remove)];
    else if (admin && p.estado === 'invitado') actions = [button('Retirar invitación', '', remove)];
    else if (admin && p.id !== state.user.id) {
      actions = [p.rol === 'admin' ? button('Quitar administrador', '', change('quitar_admin')) : button('Hacer administrador', '', change('hacer_admin')),
        button('Quitar del grupo', 'btn-danger', ask(`¿Quitar a ${p.nombre} del grupo?`, remove))];
    }
    const chip = { solicitado: ['wait', 'Quiere entrar'], invitado: ['wait', 'Invitación pendiente'] }[p.estado] || (p.rol === 'admin' ? ['ok', 'Administrador'] : null);
    return el('div', { class: 'card' }, el('div', { class: 'upload-head', style: 'margin:0' },
      el('div', { class: 'item-main' }, el('strong', {}, p.nombre, p.id === state.user.id ? ' (tú)' : ''), el('div', { class: 'muted small' }, p.usuario)),
      el('div', { class: 'account-actions' }, chip ? el('span', { class: `chip ${chip[0]}` }, chip[1]) : null, ...actions)));
  }

  function rename(g) {
    const nombre = prompt('Nuevo nombre del grupo', g.nombre);
    if (nombre && nombre.trim() !== g.nombre) chatAction(chatUrl(id), sendJson('PUT', { nombre: nombre.trim().slice(0, 60) }));
  }

  function leaveGroup(g) {
    const alone = g.miembros.filter((p) => p.estado === 'activo').length === 1;
    if (confirm(alone ? 'Eres la única persona del grupo: si sales, se borrarán el grupo y todos sus mensajes. ¿Continuar?' : `¿Salir del grupo «${g.nombre}»?`)) {
      chatAction(chatUrl(id), { method: 'DELETE' }, () => { location.hash = '#/grupos'; });
    }
  }

  async function chatUpdate() {
    let g;
    try { g = await api(chatUrl(id, '/miembros')); } catch (err) {
      painted = '';
      body.replaceChildren(el('p', { class: 'empty' }, err.message));
      return;
    }
    const now = JSON.stringify(g);
    if (now === painted) return;
    const focused = document.activeElement;
    if (painted && body.contains(focused) && focused.value) return;   // está escribiendo: se repinta después
    painted = now;
    const admin = g.rol === 'admin';
    body.replaceChildren(
      el('section', { class: 'card' },
        el('div', { class: 'upload-head' }, el('h1', { style: 'overflow-wrap:anywhere' }, g.nombre),
          el('div', { class: 'account-actions' },
            admin ? button('Cambiar nombre', '', () => rename(g)) : null,
            button('Salir del grupo', 'btn-danger', () => leaveGroup(g)))),
        admin ? el('div', { class: 'chat-forms' },
          inlineForm('Añadir a alguien', 'Nombre de usuario', 'Invitar', (usuario, clear) =>
            chatAction(chatUrl(id, '/miembros'), sendJson('POST', { usuario }), (r) => {
              clear();
              toast(r.estado === 'activo' ? `${r.nombre} ya está en el grupo` : `Invitación enviada a ${r.nombre}. Tiene que aceptarla`);
            })),
          el('p', { class: 'muted small' }, 'Código para pedir entrar: ', el('strong', { class: 'temp-pass' }, g.codigo), '. Quien lo use aparecerá aquí para que lo aceptes.')) : null),
      el('h2', { class: 'section-title' }, 'Personas'),
      el('div', { class: 'list' }, ...g.miembros.map((p) => personRow(p, admin))));
  }

  return { name: 'grupos', chatUpdate };
}
