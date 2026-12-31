# In whisper/app/chat.py
# Chat between accounts: one-to-one conversations (by request) and groups (by invitation or join code).
# Messages live in /shared/chat/chat.db (SQLite) and attachments in /shared/chat/archivos/<conversation>/.
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import auth

CHAT_DIR = "/shared/chat"
FILES_DIR = os.path.join(CHAT_DIR, "archivos")
MAX_FILE_MB = 100
MAX_TEXT = 4000
MAX_MEMBERS = 200         # per group, including invitations and requests
MAX_PENDING = 30          # chat requests sent by one person and not answered yet
RETRY_SECONDS = 24 * 3600  # before asking again somebody who rejected the request or left the chat
PAGE = 50

# Only these types are shown inside the page; anything else (HTML, SVG, PDF...) is always downloaded,
# because opening it from this address would let it act with the session of whoever opens it
INLINE = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg",
    ".m4a": "audio/mp4", ".aac": "audio/aac", ".flac": "audio/flac",
    ".mp4": "video/mp4", ".mov": "video/mp4", ".webm": "video/webm",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversaciones (
  id TEXT PRIMARY KEY,
  tipo TEXT NOT NULL,               -- directo | grupo
  pareja TEXT UNIQUE,               -- directo: the two user ids, sorted, so there is never a second chat
  nombre TEXT,                      -- grupo
  codigo TEXT UNIQUE,               -- grupo: to ask to join
  creado TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS miembros (
  conv TEXT NOT NULL REFERENCES conversaciones(id) ON DELETE CASCADE,
  usuario TEXT NOT NULL,
  rol TEXT NOT NULL DEFAULT 'miembro',   -- admin | miembro
  estado TEXT NOT NULL,             -- activo | invitado (must accept) | solicitado (an admin must accept) | salido (directo)
  invitado_por TEXT,
  desde INTEGER NOT NULL DEFAULT 0, -- only messages after this id are visible
  leido INTEGER NOT NULL DEFAULT 0, -- last message read
  cambiado REAL NOT NULL,
  PRIMARY KEY (conv, usuario)
);
CREATE INDEX IF NOT EXISTS miembros_usuario ON miembros(usuario);
CREATE TABLE IF NOT EXISTS mensajes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conv TEXT NOT NULL REFERENCES conversaciones(id) ON DELETE CASCADE,
  usuario TEXT,                     -- NULL: notice ("Ana se ha unido")
  texto TEXT NOT NULL DEFAULT '',
  archivo TEXT, archivo_nombre TEXT, archivo_tipo TEXT, archivo_bytes INTEGER,
  compartida TEXT,                  -- a transcription shared here: {"id", "nombre", "acta"} (JSON)
  creado TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS mensajes_conv ON mensajes(conv, id);
"""

router = APIRouter(prefix="/api/chat")
lock = threading.RLock()
connection = None


@contextmanager
def database():
    """One connection for the whole service, used by one request at a time; commits unless something fails."""
    global connection
    with lock:
        if connection is None:
            os.makedirs(FILES_DIR, exist_ok=True)
            connection = sqlite3.connect(os.path.join(CHAT_DIR, "chat.db"), check_same_thread=False)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.executescript(SCHEMA)
            if "compartida" not in {r[1] for r in connection.execute("PRAGMA table_info(mensajes)")}:   # older database
                connection.execute("ALTER TABLE mensajes ADD COLUMN compartida TEXT")
        with connection:
            yield connection


# --- Helpers ----------------------------------------------------------------

def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def person(users, user_id):
    user = users.get(user_id)
    return {"id": user_id, "usuario": user["usuario"] if user else "", "nombre": user["nombre"] if user else "Cuenta eliminada"}


def active_account(username):
    user = auth.find(auth.read(auth.USERS_FILE), username.strip().lower().removeprefix("@"))
    if not user or user["estado"] != "activa":
        raise HTTPException(404, "No hay ninguna cuenta activa con ese nombre de usuario")
    return user


def member(db, conv, user_id):
    return db.execute("SELECT * FROM miembros WHERE conv = ? AND usuario = ?", (conv, user_id)).fetchone()


def conversation(db, conv, user_id, *, states=("activo",), admin=False, kind=None):
    """(conversation, my membership), or an error. Not belonging looks the same as not existing."""
    row = db.execute("SELECT * FROM conversaciones WHERE id = ?", (conv,)).fetchone()
    me = member(db, conv, user_id) if row else None
    if not me or me["estado"] not in states:
        raise HTTPException(404, "Conversación no encontrada")
    if kind and row["tipo"] != kind:
        raise HTTPException(400, "Esto solo se puede hacer en un grupo")
    if admin and me["rol"] != "admin":
        raise HTTPException(403, "Solo los administradores del grupo pueden hacer esto")
    return row, me


def last_id(db, conv):
    return db.execute("SELECT COALESCE(MAX(id), 0) FROM mensajes WHERE conv = ?", (conv,)).fetchone()[0]


def notice(db, conv, text):
    db.execute("INSERT INTO mensajes (conv, texto, creado) VALUES (?, ?, ?)", (conv, text, now_iso()))


def set_member(db, conv, user_id, state, role="miembro", by=None):
    """Adds the person or changes their state. Joining starts from now: earlier messages are not shown."""
    start = last_id(db, conv)
    db.execute(
        "INSERT INTO miembros (conv, usuario, rol, estado, invitado_por, desde, leido, cambiado) VALUES (?,?,?,?,?,?,?,?) "
        "ON CONFLICT (conv, usuario) DO UPDATE SET rol=excluded.rol, estado=excluded.estado, "
        "invitado_por=excluded.invitado_por, desde=excluded.desde, leido=excluded.leido, cambiado=excluded.cambiado",
        (conv, user_id, role, state, by, start, start, time.time()))


def remove_member(db, conv, user_id):
    db.execute("DELETE FROM miembros WHERE conv = ? AND usuario = ?", (conv, user_id))


def admins(db, conv):
    return db.execute("SELECT COUNT(*) FROM miembros WHERE conv = ? AND rol = 'admin' AND estado = 'activo'", (conv,)).fetchone()[0]


def check_room(db, conv):
    if db.execute("SELECT COUNT(*) FROM miembros WHERE conv = ?", (conv,)).fetchone()[0] >= MAX_MEMBERS:
        raise HTTPException(400, f"El grupo está lleno (máximo {MAX_MEMBERS} personas)")


def delete_files(conv):
    shutil.rmtree(os.path.join(FILES_DIR, conv), ignore_errors=True)


def message_json(row, users):
    data = {"id": row["id"], "texto": row["texto"], "creado": row["creado"],
            "autor": person(users, row["usuario"]) if row["usuario"] else None, "archivo": None}
    if row["archivo"]:
        data["archivo"] = {"nombre": row["archivo_nombre"], "bytes": row["archivo_bytes"],
                           "clase": (row["archivo_tipo"] or "archivo").split("/")[0]}
    data["compartida"] = json.loads(row["compartida"]) if row["compartida"] else None
    return data


def share_message(conv, user_id, shared):
    """The message that shows a transcription shared in this chat or group (main.py checks it may be shared)."""
    with database() as db:
        can_write(db, conv, user_id)
        db.execute("INSERT INTO mensajes (conv, usuario, texto, compartida, creado) VALUES (?,?,?,?,?)",
                   (conv, user_id, "", json.dumps(shared, ensure_ascii=False), now_iso()))


# --- List of conversations ----------------------------------------------------

@router.get("")
def list_conversations(request: Request):
    """Chats, groups, invitations and requests of the user, the most recent first."""
    me = request.state.user["id"]
    users = auth.read(auth.USERS_FILE)
    result = []
    with database() as db:
        rows = db.execute(
            "SELECT c.*, m.rol, m.estado, m.invitado_por, m.desde, m.leido FROM miembros m "
            "JOIN conversaciones c ON c.id = m.conv WHERE m.usuario = ? AND m.estado != 'salido'", (me,)).fetchall()
        for row in rows:
            conv, active = row["id"], row["estado"] == "activo"
            item = {"id": conv, "tipo": row["tipo"], "nombre": row["nombre"], "estado": row["estado"], "rol": row["rol"],
                    "invitado_por": person(users, row["invitado_por"]) if row["invitado_por"] else None,
                    "fecha": row["creado"], "ultimo": None, "sin_leer": 0, "por_aprobar": 0}
            if row["tipo"] == "directo":
                other = db.execute("SELECT usuario, estado FROM miembros WHERE conv = ? AND usuario != ?", (conv, me)).fetchone()
                item["otro"] = {**person(users, other["usuario"]), "estado": other["estado"]}
                item["nombre"] = item["otro"]["nombre"]
            else:
                item["miembros"] = db.execute("SELECT COUNT(*) FROM miembros WHERE conv = ? AND estado = 'activo'", (conv,)).fetchone()[0]
                if active and row["rol"] == "admin":
                    item["por_aprobar"] = db.execute(
                        "SELECT COUNT(*) FROM miembros WHERE conv = ? AND estado = 'solicitado'", (conv,)).fetchone()[0]
            if active:
                last = db.execute("SELECT * FROM mensajes WHERE conv = ? AND id > ? ORDER BY id DESC LIMIT 1", (conv, row["desde"])).fetchone()
                if last:
                    item["ultimo"], item["fecha"] = message_json(last, users), last["creado"]
                    item["ultimo"]["texto"] = item["ultimo"]["texto"][:120]
                item["sin_leer"] = db.execute(
                    "SELECT COUNT(*) FROM mensajes WHERE conv = ? AND id > ? AND usuario IS NOT NULL AND usuario != ?",
                    (conv, max(row["leido"], row["desde"]), me)).fetchone()[0]
            result.append(item)
    return sorted(result, key=lambda i: i["fecha"], reverse=True)


# --- Starting a chat or a group -----------------------------------------------

class Username(BaseModel):
    usuario: str = Field(max_length=81)


class GroupName(BaseModel):
    nombre: str = Field(max_length=60)


class JoinCode(BaseModel):
    codigo: str = Field(max_length=40)


def group_name(text):
    name = " ".join(text.split())
    if not name:
        raise HTTPException(400, "Escribe el nombre del grupo")
    return name


@router.post("/directo")
def request_chat(body: Username, request: Request):
    """Sends a chat request. If the other person had already sent one, the chat starts."""
    me, other = request.state.user["id"], active_account(body.usuario)["id"]
    if me == other:
        raise HTTPException(400, "Ese es tu propio usuario")
    pair = ":".join(sorted((me, other)))
    with database() as db:
        row = db.execute("SELECT id FROM conversaciones WHERE pareja = ?", (pair,)).fetchone()
        conv = row["id"] if row else secrets.token_hex(8)
        mine, theirs = (member(db, conv, me), member(db, conv, other)) if row else (None, None)
        if theirs and theirs["estado"] == "activo":
            if mine["estado"] != "activo":     # accepts their request, or comes back to a chat they kept
                set_member(db, conv, me, "activo")
            return {"id": conv, "estado": "activo"}
        if theirs and theirs["estado"] == "invitado":
            raise HTTPException(409, "Ya le enviaste una solicitud. Falta que la acepte")
        if theirs and time.time() - theirs["cambiado"] < RETRY_SECONDS:
            raise HTTPException(429, "Esa persona no ha aceptado el chat. Podrás enviarle otra solicitud mañana")
        pending = db.execute("SELECT COUNT(*) FROM miembros m JOIN conversaciones c ON c.id = m.conv "
                             "WHERE c.tipo = 'directo' AND m.invitado_por = ? AND m.estado = 'invitado'", (me,)).fetchone()[0]
        if pending >= MAX_PENDING:
            raise HTTPException(429, "Tienes demasiadas solicitudes sin responder")
        if not row:
            db.execute("INSERT INTO conversaciones (id, tipo, pareja, creado) VALUES (?, 'directo', ?, ?)", (conv, pair, now_iso()))
        if not mine or mine["estado"] != "activo":
            set_member(db, conv, me, "activo")
        set_member(db, conv, other, "invitado", by=me)
    return {"id": conv, "estado": "pendiente"}


@router.post("/grupos")
def create_group(body: GroupName, request: Request):
    conv = secrets.token_hex(8)
    with database() as db:
        db.execute("INSERT INTO conversaciones (id, tipo, nombre, codigo, creado) VALUES (?, 'grupo', ?, ?, ?)",
                   (conv, group_name(body.nombre), secrets.token_hex(5), now_iso()))
        set_member(db, conv, request.state.user["id"], "activo", "admin")
        notice(db, conv, f"{request.state.user['nombre']} ha creado el grupo")
    return {"id": conv}


@router.post("/unirse")
def ask_to_join(body: JoinCode, request: Request):
    """Asks to join a group with its code; one of its administrators has to approve it."""
    me = request.state.user["id"]
    with database() as db:
        row = db.execute("SELECT * FROM conversaciones WHERE codigo = ?", (body.codigo.strip().lower(),)).fetchone()
        if not row:
            raise HTTPException(404, "No hay ningún grupo con ese código")
        mine = member(db, row["id"], me)
        if mine and mine["estado"] == "invitado":   # an administrator had already invited this person
            join(db, row["id"], request.state.user)
        elif mine:
            raise HTTPException(409, "Ya estás en ese grupo" if mine["estado"] == "activo" else "Ya has pedido entrar. Falta que un administrador te acepte")
        else:
            check_room(db, row["id"])
            set_member(db, row["id"], me, "solicitado")
        return {"id": row["id"], "nombre": row["nombre"], "estado": member(db, row["id"], me)["estado"]}


def join(db, conv, user):
    set_member(db, conv, user["id"], "activo")
    notice(db, conv, f"{user['nombre']} se ha unido al grupo")


# --- One conversation -----------------------------------------------------------

@router.post("/{conv}/aceptar")
def accept(conv: str, request: Request):
    with database() as db:
        row, _ = conversation(db, conv, request.state.user["id"], states=("invitado",))
        if row["tipo"] == "grupo":
            join(db, conv, request.state.user)
        else:
            set_member(db, conv, request.state.user["id"], "activo")
    return {"id": conv}


@router.delete("/{conv}")
def leave(conv: str, request: Request):
    """Reject an invitation, cancel a request, or leave a chat or group."""
    me, empty = request.state.user["id"], False
    with database() as db:
        row, mine = conversation(db, conv, me, states=("activo", "invitado", "solicitado"))
        if row["tipo"] == "directo":
            # The wait before asking me again only makes sense if I am the one turning the other person away
            alone = db.execute("SELECT 1 FROM miembros WHERE conv = ? AND usuario != ? AND estado = 'salido'", (conv, me)).fetchone()
            db.execute("UPDATE miembros SET estado = 'salido', cambiado = ? WHERE conv = ? AND usuario = ?",
                       (0 if alone else time.time(), conv, me))
            # My unanswered request is withdrawn (nobody rejected it: it can be sent again at any time)
            db.execute("UPDATE miembros SET estado = 'salido', cambiado = 0 WHERE conv = ? AND estado = 'invitado'", (conv,))
            empty = not db.execute("SELECT 1 FROM miembros WHERE conv = ? AND estado != 'salido'", (conv,)).fetchone()
            if empty:  # the row stays, to remember who rejected whom; the content goes
                db.execute("DELETE FROM mensajes WHERE conv = ?", (conv,))
        else:
            remove_member(db, conv, me)
            if mine["estado"] == "activo":
                heir = db.execute("SELECT usuario FROM miembros WHERE conv = ? AND estado = 'activo' ORDER BY cambiado LIMIT 1", (conv,)).fetchone()
                if not heir:
                    empty = True
                    db.execute("DELETE FROM conversaciones WHERE id = ?", (conv,))
                else:
                    notice(db, conv, f"{request.state.user['nombre']} ha salido del grupo")
                    if not admins(db, conv):  # a group always has an administrator: the longest-standing member
                        db.execute("UPDATE miembros SET rol = 'admin' WHERE conv = ? AND usuario = ?", (conv, heir["usuario"]))
                        notice(db, conv, f"{person(auth.read(auth.USERS_FILE), heir['usuario'])['nombre']} administra ahora el grupo")
    if empty:
        delete_files(conv)
    return {"ok": True}


@router.get("/{conv}/mensajes")
def get_messages(conv: str, request: Request, despues: Optional[int] = Query(None), antes: Optional[int] = Query(None)):
    """The last messages; or the ones after / before a given id."""
    with database() as db:
        _, me = conversation(db, conv, request.state.user["id"])
        if despues is not None:
            rows = db.execute("SELECT * FROM mensajes WHERE conv = ? AND id > ? ORDER BY id LIMIT 200",
                              (conv, max(despues, me["desde"]))).fetchall()
            more = False
        else:
            rows = db.execute("SELECT * FROM mensajes WHERE conv = ? AND id > ? AND id < ? ORDER BY id DESC LIMIT ?",
                              (conv, me["desde"], antes if antes is not None else 2 ** 62, PAGE + 1)).fetchall()
            more, rows = len(rows) > PAGE, rows[:PAGE][::-1]
    users = auth.read(auth.USERS_FILE)
    return {"mensajes": [message_json(r, users) for r in rows], "hay_mas": more}


def can_write(db, conv, user_id):
    row, _ = conversation(db, conv, user_id)
    if row["tipo"] == "directo" and db.execute(
            "SELECT 1 FROM miembros WHERE conv = ? AND usuario != ? AND estado != 'activo'", (conv, user_id)).fetchone():
        raise HTTPException(409, "La otra persona no ha aceptado el chat o ya no está en él")


@router.post("/{conv}/mensajes")
def send_message(conv: str, request: Request, texto: str = Form(""), archivo: Optional[UploadFile] = File(None)):
    me, text = request.state.user["id"], texto.strip()
    if len(text) > MAX_TEXT:
        raise HTTPException(400, f"El mensaje es demasiado largo (máximo {MAX_TEXT} caracteres)")
    if not text and not archivo:
        raise HTTPException(400, "El mensaje está vacío")
    with database() as db:
        can_write(db, conv, me)

    stored = name = kind = size = path = None
    if archivo:
        if archivo.size > MAX_FILE_MB * 1024 * 1024:
            raise HTTPException(413, f"El archivo es demasiado grande (máximo {MAX_FILE_MB} MB)")
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", os.path.basename(archivo.filename or ""))[-150:] or "archivo"
        kind = INLINE.get(os.path.splitext(name)[1].lower())
        if kind == "video/webm" and (archivo.content_type or "").startswith("audio/"):
            kind = "audio/webm"                # voice notes recorded in the browser
        stored, size = secrets.token_hex(16), archivo.size
        path = os.path.join(FILES_DIR, conv, stored)
        os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        if path:
            with open(path, "wb") as out:      # outside the lock: big files must not stop the other chats
                shutil.copyfileobj(archivo.file, out, 1024 * 1024)
        with database() as db:
            can_write(db, conv, me)            # may have been removed while the file was being saved
            cursor = db.execute(
                "INSERT INTO mensajes (conv, usuario, texto, archivo, archivo_nombre, archivo_tipo, archivo_bytes, creado) "
                "VALUES (?,?,?,?,?,?,?,?)", (conv, me, text, stored, name, kind, size, now_iso()))
            row = db.execute("SELECT * FROM mensajes WHERE id = ?", (cursor.lastrowid,)).fetchone()
    except Exception:
        if path and os.path.exists(path):
            os.remove(path)
        raise
    return message_json(row, auth.read(auth.USERS_FILE))


class ReadMark(BaseModel):
    id: int = Field(ge=0, lt=2 ** 62)


@router.post("/{conv}/leido")
def mark_read(conv: str, body: ReadMark, request: Request):
    with database() as db:
        conversation(db, conv, request.state.user["id"])
        db.execute("UPDATE miembros SET leido = MAX(leido, MIN(?, ?)) WHERE conv = ? AND usuario = ?",
                   (body.id, last_id(db, conv), conv, request.state.user["id"]))
    return {"ok": True}


@router.get("/{conv}/archivos/{message_id}")
def get_file(conv: str, message_id: int, request: Request, descargar: bool = Query(False)):
    with database() as db:
        _, me = conversation(db, conv, request.state.user["id"])
        row = db.execute("SELECT * FROM mensajes WHERE id = ? AND conv = ? AND id > ? AND archivo IS NOT NULL",
                         (message_id, conv, me["desde"])).fetchone()
    path = os.path.join(FILES_DIR, conv, row["archivo"]) if row else None
    if not path or not os.path.isfile(path):
        raise HTTPException(404, "Archivo no encontrado")
    inline = row["archivo_tipo"] and not descargar
    return FileResponse(path, media_type=row["archivo_tipo"] or "application/octet-stream", headers={
        "Content-Disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(row['archivo_nombre'])}",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; sandbox",
        "Cache-Control": "private, max-age=3600",
    })


# --- Managing a group -------------------------------------------------------------

@router.get("/{conv}/miembros")
def group_info(conv: str, request: Request):
    """Name and members. Invitations, requests and the join code are only for administrators."""
    users = auth.read(auth.USERS_FILE)
    with database() as db:
        row, me = conversation(db, conv, request.state.user["id"], kind="grupo")
        admin = me["rol"] == "admin"
        people = [{**person(users, m["usuario"]), "rol": m["rol"], "estado": m["estado"]}
                  for m in db.execute("SELECT * FROM miembros WHERE conv = ? ORDER BY estado = 'solicitado' DESC, "
                                      "estado = 'activo' DESC, rol = 'admin' DESC, cambiado", (conv,))
                  if admin or m["estado"] == "activo"]
    return {"id": conv, "nombre": row["nombre"], "rol": me["rol"], "codigo": row["codigo"] if admin else None, "miembros": people}


@router.put("/{conv}")
def rename_group(conv: str, body: GroupName, request: Request):
    name = group_name(body.nombre)
    with database() as db:
        conversation(db, conv, request.state.user["id"], admin=True, kind="grupo")
        db.execute("UPDATE conversaciones SET nombre = ? WHERE id = ?", (name, conv))
        notice(db, conv, f"{request.state.user['nombre']} ha cambiado el nombre del grupo a «{name}»")
    return {"nombre": name}


@router.post("/{conv}/miembros")
def invite(conv: str, body: Username, request: Request):
    """Invites somebody (who has to accept). If they had asked to join, they are in."""
    with database() as db:
        conversation(db, conv, request.state.user["id"], admin=True, kind="grupo")
        user = active_account(body.usuario)
        theirs = member(db, conv, user["id"])
        if theirs and theirs["estado"] == "solicitado":
            join(db, conv, user)
            return {"estado": "activo", "nombre": user["nombre"]}
        if theirs:
            raise HTTPException(409, "Ya está en el grupo" if theirs["estado"] == "activo" else "Ya tiene una invitación pendiente")
        check_room(db, conv)
        set_member(db, conv, user["id"], "invitado", by=request.state.user["id"])
    return {"estado": "invitado", "nombre": user["nombre"]}


class MemberChange(BaseModel):
    accion: Literal["aprobar", "hacer_admin", "quitar_admin"]


@router.put("/{conv}/miembros/{user_id}")
def change_member(conv: str, user_id: str, body: MemberChange, request: Request):
    user = person(auth.read(auth.USERS_FILE), user_id)
    with database() as db:
        conversation(db, conv, request.state.user["id"], admin=True, kind="grupo")
        theirs = member(db, conv, user_id)
        if not theirs or theirs["estado"] != ("solicitado" if body.accion == "aprobar" else "activo"):
            raise HTTPException(404, "Esa persona ya no está en la lista. Recarga la página")
        if body.accion == "aprobar":
            join(db, conv, user)
        else:
            role = "admin" if body.accion == "hacer_admin" else "miembro"
            if role == "miembro" and theirs["rol"] == "admin" and admins(db, conv) == 1:
                raise HTTPException(400, "El grupo necesita al menos un administrador. Nombra antes a otra persona")
            if role != theirs["rol"]:
                db.execute("UPDATE miembros SET rol = ? WHERE conv = ? AND usuario = ?", (role, conv, user_id))
                notice(db, conv, f"{user['nombre']} {'es ahora administrador/a' if role == 'admin' else 'ya no administra el grupo'}")
    return {"ok": True}


@router.delete("/{conv}/miembros/{user_id}")
def remove(conv: str, user_id: str, request: Request):
    """Removes a member, withdraws an invitation or rejects a request to join."""
    if user_id == request.state.user["id"]:
        raise HTTPException(400, "Para salir tú, usa «Salir del grupo»")
    with database() as db:
        conversation(db, conv, request.state.user["id"], admin=True, kind="grupo")
        theirs = member(db, conv, user_id)
        if not theirs:
            raise HTTPException(404, "Esa persona ya no está en el grupo")
        remove_member(db, conv, user_id)
        if theirs["estado"] == "activo":
            notice(db, conv, f"{request.state.user['nombre']} ha quitado del grupo a {person(auth.read(auth.USERS_FILE), user_id)['nombre']}")
    return {"ok": True}
