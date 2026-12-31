// Transcriptor — página para entrar o crear una cuenta.
'use strict';

const $ = (id) => document.getElementById(id);
const form = $('form');
let creating = false;
let first = false;      // todavía no hay ninguna cuenta: la primera será la del administrador

function message(text, ok) {
  $('msg').textContent = text;
  $('msg').className = `form-msg${ok ? ' ok' : ''}`;
  $('msg').hidden = !text;
}

function setMode(create) {
  creating = create;
  $('title').textContent = first ? 'Crea la primera cuenta' : create ? 'Crear cuenta' : 'Entrar';
  $('submit').textContent = create ? 'Crear cuenta' : 'Entrar';
  $('intro').hidden = !create;
  $('intro').textContent = first
    ? 'Será la cuenta de administrador: verá las transcripciones que ya había y aprobará las cuentas de los demás.'
    : 'El administrador tendrá que aprobarla antes de que puedas entrar.';
  for (const [row, field] of [['name-row', 'nombre'], ['repeat-row', 'repetir']]) {
    $(row).hidden = !create;
    form.elements[field].disabled = !create;
  }
  $('user-hint').hidden = $('pass-hint').hidden = !create;
  form.elements.clave.autocomplete = create ? 'new-password' : 'current-password';
  $('switch').hidden = first;
  $('switch-text').textContent = create ? '¿Ya tienes cuenta?' : '¿No tienes cuenta?';
  $('switch-btn').textContent = create ? 'Entrar' : 'Crear una cuenta';
  message('');
}

$('switch-btn').addEventListener('click', () => {
  setMode(!creating);
  form.elements[creating ? 'nombre' : 'usuario'].focus();
});

form.addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const f = form.elements;
  if (creating && f.clave.value !== f.repetir.value) { message('Las dos contraseñas no coinciden'); return; }
  message('');
  $('submit').disabled = true;
  try {
    const body = { usuario: f.usuario.value, clave: f.clave.value };
    if (creating) body.nombre = f.nombre.value;
    const res = await fetch(creating ? '/api/cuentas' : '/api/sesion', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `Error ${res.status}`);
    if (data.usuario.estado === 'activa') { location.reload(); return; }  // conserva el #/... al que se quería ir
    f.clave.value = f.repetir.value = '';
    setMode(false);
    message('Cuenta creada. Podrás entrar cuando el administrador la apruebe.', true);
  } catch (err) {
    message(err instanceof TypeError ? 'No se pudo conectar con el transcriptor' : err.message);
  }
  $('submit').disabled = false;
});

fetch('/api/sesion').then((r) => r.json()).then((s) => {
  first = s.primera;
  if (first) setMode(true);
}).catch(() => message('No se pudo conectar con el transcriptor'));
