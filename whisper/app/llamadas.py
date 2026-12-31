# In whisper/app/llamadas.py
# Audio and video calls between accounts (WebRTC). This service only puts the browsers in touch
# (signalling over a WebSocket) and keeps the call history; sound and image go from browser to browser.
# Calls are made from a chat or a group: whoever can write there can call. Groups: up to MAX_PEOPLE at once
# (every browser sends its video to every other one, so more people would need a media server).
# Live transcription (optional, anybody in the call turns it on for everybody): each browser sends only its own
# microphone, cut into phrases (16 kHz, 16-bit mono PCM, binary WebSocket frames); this service transcribes them with
# the same local Whisper model and passes the text, with who said it, to everybody in the call.
import asyncio
import json
import os
import secrets
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool

import auth
import chat

MAX_PEOPLE = 6
RING_SECONDS = 45
MAX_SIGNAL = 64 * 1024       # an SDP offer is a few KB
HISTORY = 100
VOICE_RATE = 16000
MAX_PHRASE = 30 * VOICE_RATE * 2   # bytes: the browser cuts phrases at 20 s
MAX_WAITING = 8                    # phrases of one call waiting for Whisper; beyond that they are dropped
MAX_LINES = 5000

# Set by main.py: (16-bit PCM bytes, language, previous text, user id) -> text. A hook, to avoid importing main.
transcriber = None
voice_lock = asyncio.Lock()        # one phrase at a time (in arrival order), whatever the call
pending = 0                        # phrases of all calls waiting or being transcribed: main.py pauses audio files meanwhile

SCHEMA = """
CREATE TABLE IF NOT EXISTS llamadas (
  id TEXT PRIMARY KEY,
  conv TEXT NOT NULL REFERENCES conversaciones(id) ON DELETE CASCADE,
  iniciador TEXT NOT NULL,
  tipo TEXT NOT NULL,                   -- audio | video
  inicio TEXT NOT NULL,
  contestada TEXT,                      -- when a second person joined
  fin TEXT,
  estado TEXT NOT NULL,                 -- en_curso | completada | sin_respuesta | rechazada | cancelada
  invitados TEXT NOT NULL DEFAULT '[]', -- people who were rung
  participantes TEXT NOT NULL DEFAULT '[]',
  rechazaron TEXT NOT NULL DEFAULT '[]',
  transcripcion TEXT NOT NULL DEFAULT '[]' -- live transcription: [{usuario, nombre, t, d, texto}]
);
CREATE INDEX IF NOT EXISTS llamadas_conv ON llamadas(conv, inicio);
"""

router = APIRouter(prefix="/api/llamadas")
ready = False


@contextmanager
def database():
    """The chat database, with the calls table."""
    global ready
    with chat.database() as db:
        if not ready:
            db.executescript(SCHEMA)
            if "transcripcion" not in {r[1] for r in db.execute("PRAGMA table_info(llamadas)")}:   # older table
                db.execute("ALTER TABLE llamadas ADD COLUMN transcripcion TEXT NOT NULL DEFAULT '[]'")
            # Calls that were going on when the service stopped are over
            db.execute("UPDATE llamadas SET estado = CASE WHEN contestada IS NULL THEN 'sin_respuesta' ELSE 'completada' END, "
                       "fin = COALESCE(fin, inicio) WHERE estado = 'en_curso'")
            ready = True
        yield db


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def ice_servers():
    """STUN/TURN servers for the browsers, from ICE_SERVERS (JSON). None by default: with nothing outside,
    calls work between devices that can reach each other directly (same computer or same network)."""
    try:
        servers = json.loads(os.environ.get("ICE_SERVERS", "[]"))
        return servers if isinstance(servers, list) else []
    except ValueError:
        return []


# --- Calls in progress (in memory) ------------------------------------------------

class Call:
    def __init__(self, conv, kind, name, tipo, initiator, invited):
        self.id = secrets.token_hex(8)
        self.conv, self.kind, self.name, self.tipo = conv, kind, name, tipo
        self.initiator = initiator
        self.invited = set(invited)          # rung (everybody active in the chat but the initiator)
        self.people = {}                     # user id -> websocket, those in the call now
        self.joined = set()                  # everybody who was in it at some point
        self.declined = set()
        self.ringing = True
        self.answered = None
        self.started = time.time()
        self.transcribing = False
        self.language = "es"
        self.lines = []                      # live transcription, ordered by time
        self.waiting = 0                     # phrases waiting for Whisper


calls = {}       # id -> Call
sockets = {}     # user id -> set of websockets (one per open page)


def users():
    return auth.read(auth.USERS_FILE)


def info(call, viewer, all_users=None):
    """What a page needs to show the call. In a one-to-one call the name is the other person's."""
    all_users = all_users or users()
    name = call.name
    if call.kind == "directo":
        other = call.initiator if viewer != call.initiator else next(iter(call.invited))
        name = chat.person(all_users, other)["nombre"]
    return {"id": call.id, "conv": call.conv, "conv_tipo": call.kind, "nombre": name, "tipo": call.tipo,
            "de": chat.person(all_users, call.initiator),
            "participantes": [chat.person(all_users, u) for u in call.people],
            "contestada": call.answered, "transcribiendo": call.transcribing, "idioma": call.language}


async def send(ws, message):
    try:
        await ws.send_json(message)
    except Exception:
        pass


async def to_user(user_id, message, skip=None):
    for ws in list(sockets.get(user_id, ())):
        if ws is not skip:
            await send(ws, message)


def save(call, final=None):
    with database() as db:
        db.execute("UPDATE llamadas SET contestada = ?, fin = ?, estado = ?, participantes = ?, rechazaron = ?, transcripcion = ? WHERE id = ?", (
            datetime.fromtimestamp(call.answered, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z") if call.answered else None,
            now_iso() if final else None, final or "en_curso", json.dumps(sorted(call.joined)), json.dumps(sorted(call.declined)),
            json.dumps(call.lines, ensure_ascii=False), call.id))


async def end(call, state):
    if calls.pop(call.id, None) is None:
        return
    save(call, state)
    message = {"t": "terminada", "id": call.id, "estado": state}
    for user_id in call.invited | call.joined | {call.initiator}:
        await to_user(user_id, message)


async def stop_ringing(call):
    """After RING_SECONDS nobody else is rung; a call nobody answered is over."""
    await asyncio.sleep(RING_SECONDS)
    if call.id not in calls or not call.ringing:
        return
    call.ringing = False
    if not call.answered:
        await end(call, "sin_respuesta")
        return
    for user_id in call.invited - call.joined:
        await to_user(user_id, {"t": "atendida", "id": call.id})


async def leave(call, user_id, ws):
    if call.people.get(user_id) is not ws:
        return
    del call.people[user_id]
    for other in call.people.values():
        await send(other, {"t": "sale", "id": call.id, "usuario": user_id})
    if not call.answered:
        await end(call, "cancelada")             # the caller hung up before anybody answered
    elif not call.people or (call.kind == "directo" and len(call.people) < 2):
        await end(call, "completada")
    else:
        save(call)


# --- Requests from a page ---------------------------------------------------------------

def check_call(conv, user_id):
    """(kind, name, people to ring) if the user may call in this chat; HTTPException otherwise."""
    all_users = users()
    with database() as db:
        row, _ = chat.conversation(db, conv, user_id)
        if row["tipo"] == "directo":
            chat.can_write(db, conv, user_id)
        members = [r[0] for r in db.execute("SELECT usuario FROM miembros WHERE conv = ? AND estado = 'activo'", (conv,))]
    others = [u for u in members if u != user_id and all_users.get(u, {}).get("estado") == "activa"]
    return row["tipo"], row["nombre"], others


async def start(ws, user, message):
    tipo = "video" if message.get("tipo") == "video" else "audio"
    conv = str(message.get("conv", ""))[:40]
    kind, name, others = check_call(conv, user["id"])
    current = next((c for c in calls.values() if c.conv == conv), None)
    if current:                                  # somebody already called here: join that call
        await send(ws, {"t": "existe", "llamada": info(current, user["id"])})
        return
    if not others:
        raise HTTPException(409, "No hay nadie más en esta conversación a quien llamar")
    call = Call(conv, kind, name, tipo, user["id"], others)
    calls[call.id] = call
    call.people[user["id"]] = ws
    call.joined.add(user["id"])
    with database() as db:
        db.execute("INSERT INTO llamadas (id, conv, iniciador, tipo, inicio, estado, invitados, participantes) VALUES (?,?,?,?,?,?,?,?)",
                   (call.id, conv, user["id"], tipo, now_iso(), "en_curso", json.dumps(sorted(others)), json.dumps([user["id"]])))
    all_users = users()
    await send(ws, {"t": "creada", "llamada": info(call, user["id"], all_users)})
    for other in others:
        await to_user(other, {"t": "entrante", "llamada": info(call, other, all_users)})
    asyncio.create_task(stop_ringing(call))


async def join(ws, user, message):
    call = calls.get(str(message.get("id", "")))
    if not call:
        raise HTTPException(404, "La llamada ya ha terminado")
    check_call(call.conv, user["id"])            # still in the chat
    old = call.people.get(user["id"])
    if old is ws:
        return
    if not old and len(call.people) >= MAX_PEOPLE:
        raise HTTPException(409, f"La llamada está completa (máximo {MAX_PEOPLE} personas)")
    if old:                                      # joined from another page: that one leaves the call
        await send(old, {"t": "terminada", "id": call.id, "estado": "otro_dispositivo"})
    existing = [u for u in call.people if u != user["id"]]
    call.people[user["id"]] = ws
    call.joined.add(user["id"])
    call.declined.discard(user["id"])
    if not call.answered and len(call.people) >= 2:
        call.answered = time.time()
    if call.kind == "directo":
        call.ringing = False
    save(call)
    all_users = users()
    await send(ws, {"t": "unido", "llamada": info(call, user["id"], all_users), "pares": existing, "lineas": call.lines})
    await to_user(user["id"], {"t": "atendida", "id": call.id}, skip=ws)
    for other in existing:
        await send(call.people[other], {"t": "entra", "id": call.id, "usuario": chat.person(all_users, user["id"])})


async def decline(ws, user, message):
    call = calls.get(str(message.get("id", "")))
    if not call or user["id"] not in call.invited or user["id"] in call.people:
        return
    call.declined.add(user["id"])
    await to_user(user["id"], {"t": "atendida", "id": call.id}, skip=ws)
    if not call.answered and call.invited <= call.declined:
        await end(call, "rechazada")
    else:
        save(call)


async def signal(ws, user, message):
    """Offers, answers, network candidates and mic/camera state, passed on to another person in the call."""
    call = calls.get(str(message.get("id", "")))
    target = str(message.get("a", ""))
    if call and call.people.get(user["id"]) is ws and target in call.people:
        await send(call.people[target], {"t": "senal", "id": call.id, "de": user["id"], "datos": message.get("datos")})


# --- Live transcription ------------------------------------------------------------------

def call_of(ws, user_id):
    return next((c for c in calls.values() if c.people.get(user_id) is ws), None)


async def to_call(call, message):
    for ws in list(call.people.values()):
        await send(ws, message)


async def set_transcription(ws, user, message):
    """Anybody in the call turns it on or off for everybody; all of them are told who did it."""
    call = calls.get(str(message.get("id", "")))
    if not call or call.people.get(user["id"]) is not ws:
        return
    if transcriber is None:
        raise HTTPException(503, "La transcripción no está disponible en este servidor")
    active = bool(message.get("activa"))
    language = str(message.get("idioma", call.language))[:5]
    language = language if language.isalpha() else call.language
    who = chat.person(users(), user["id"])
    if active == call.transcribing:
        if active and language != call.language:      # the language changed while transcribing
            call.language = language
            await to_call(call, {"t": "transcripcion_idioma", "id": call.id, "idioma": language, "por": who})
        return
    call.transcribing = active
    if active:
        call.language = language
    await to_call(call, {"t": "transcripcion", "id": call.id, "activa": active, "idioma": call.language, "por": who})


async def voice(ws, user, data):
    """A phrase said by this person (their own microphone only), transcribed in the order it arrives."""
    global pending
    call = call_of(ws, user["id"])
    if not call or not call.transcribing or transcriber is None or not 3200 <= len(data) <= MAX_PHRASE or len(data) % 2:
        return
    if call.waiting >= MAX_WAITING:              # Whisper cannot keep up: better lose a phrase than fall minutes behind
        await send(ws, {"t": "transcripcion_lenta", "id": call.id})
        return
    seconds = len(data) / 2 / VOICE_RATE
    said = time.time() - seconds - (call.answered or call.started)
    call.waiting += 1
    pending += 1
    asyncio.create_task(transcribe_phrase(call, user["id"], data, max(0.0, said), seconds))


async def transcribe_phrase(call, user_id, data, said, seconds):
    global pending
    try:
        async with voice_lock:              # phrases of a call that has just ended are still kept
            previous = next((l["texto"] for l in reversed(call.lines) if l["usuario"] == user_id), "")
            try:
                text = await run_in_threadpool(transcriber, data, call.language, previous, user_id)
            except Exception as exc:  # a bad phrase must not stop the others
                print(f"llamada {call.id}: {exc}", flush=True)
                return
    finally:
        call.waiting -= 1
        pending -= 1
    if not text or len(call.lines) >= MAX_LINES:
        return
    line = {"usuario": user_id, "nombre": chat.person(users(), user_id)["nombre"], "t": round(said, 1), "d": round(seconds, 1), "texto": text}
    call.lines.append(line)
    call.lines.sort(key=lambda l: l["t"])
    with database() as db:
        db.execute("UPDATE llamadas SET transcripcion = ? WHERE id = ?", (json.dumps(call.lines, ensure_ascii=False), call.id))
    await to_call(call, {"t": "texto", "id": call.id, "linea": line})


def same_origin(ws):
    """Only pages of this same address may open the connection (the session cookie travels with any page)."""
    origin = ws.headers.get("origin")
    return not origin or urlsplit(origin).netloc == ws.headers.get("host")


@router.websocket("/ws")
async def socket(ws: WebSocket):
    user = auth.current_user(ws)
    if not user or not same_origin(ws):
        await ws.close(code=4401)
        return
    await ws.accept()
    sockets.setdefault(user["id"], set()).add(ws)
    await send(ws, {"t": "hola", "yo": user["id"]})
    all_users = users()
    for call in list(calls.values()):          # a page opened while somebody is calling also rings
        if call.ringing and user["id"] in call.invited - call.declined and user["id"] not in call.people:
            await send(ws, {"t": "entrante", "llamada": info(call, user["id"], all_users)})
    actions = {"llamar": start, "unirse": join, "rechazar": decline, "senal": signal, "transcripcion": set_transcription}
    try:
        while True:
            frame = await ws.receive()
            if frame["type"] == "websocket.disconnect":
                break
            if frame.get("bytes") is not None:     # a phrase for the live transcription
                await voice(ws, user, frame["bytes"])
                continue
            raw = frame.get("text") or ""
            if len(raw) > MAX_SIGNAL:
                continue
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            kind = message.get("t")
            try:
                if kind == "colgar":
                    call = calls.get(str(message.get("id", "")))
                    if call:
                        await leave(call, user["id"], ws)
                elif kind in actions:
                    await actions[kind](ws, user, message)
            except HTTPException as err:
                await send(ws, {"t": "error", "mensaje": err.detail, "id": message.get("id")})
    except WebSocketDisconnect:
        pass
    finally:
        sockets.get(user["id"], set()).discard(ws)
        for call in list(calls.values()):
            await leave(call, user["id"], ws)


# --- History ---------------------------------------------------------------------------

@router.get("/config")
def config():
    return {"ice": ice_servers(), "max": MAX_PEOPLE}


@router.get("")
async def history(request: Request):
    """Calls in progress that the user can join, and the latest calls of their chats and groups."""
    me = request.state.user["id"]
    all_users = users()
    with database() as db:
        rows = db.execute(
            "SELECT l.*, c.tipo AS conv_tipo, c.nombre AS conv_nombre, c.pareja FROM llamadas l "
            "JOIN conversaciones c ON c.id = l.conv "
            "JOIN miembros m ON m.conv = l.conv AND m.usuario = ? AND m.estado = 'activo' "
            "ORDER BY l.inicio DESC LIMIT 400", (me,)).fetchall()
    result = []
    for row in rows:
        invited, joined, declined = (json.loads(row[k]) for k in ("invitados", "participantes", "rechazaron"))
        if row["iniciador"] != me and me not in invited and me not in joined:
            continue
        outgoing = row["iniciador"] == me
        if row["id"] in calls:
            state = "en_curso"
        elif me in joined and row["contestada"]:
            state = "completada"
        elif outgoing:
            state = row["estado"] if row["estado"] != "completada" else "sin_respuesta"
        else:
            state = "rechazada" if me in declined else "perdida"
        if row["conv_tipo"] == "directo":
            other = next((u for u in row["pareja"].split(":") if u != me), me)
            name, contact = chat.person(all_users, other)["nombre"], chat.person(all_users, other)
        else:
            name, contact = row["conv_nombre"], None
        seconds = None
        if row["contestada"] and row["fin"] and state == "completada":
            seconds = max(0, int((datetime.fromisoformat(row["fin"].replace("Z", "+00:00"))
                                  - datetime.fromisoformat(row["contestada"].replace("Z", "+00:00"))).total_seconds()))
        result.append({"id": row["id"], "conv": row["conv"], "conv_tipo": row["conv_tipo"], "nombre": name, "contacto": contact,
                       "tipo": row["tipo"], "saliente": outgoing, "estado": state, "inicio": row["inicio"], "segundos": seconds,
                       "de": chat.person(all_users, row["iniciador"]), "lineas": len(json.loads(row["transcripcion"] or "[]"))})
        if len(result) >= HISTORY:
            break
    with database() as db:
        mine = {r[0] for r in db.execute("SELECT conv FROM miembros WHERE usuario = ? AND estado = 'activo'", (me,))}
    live = [info(c, me, all_users) for c in list(calls.values()) if c.conv in mine and me not in c.people]
    return {"activas": live, "historial": result}


def transcript(call_id, user_id):
    """A finished call's live transcription, for someone who took part in it (or was rung) and is still in that chat.
    None if there is no such call for this user."""
    all_users = users()
    with database() as db:
        row = db.execute(
            "SELECT l.*, c.tipo AS conv_tipo, c.nombre AS conv_nombre, c.pareja FROM llamadas l "
            "JOIN conversaciones c ON c.id = l.conv "
            "JOIN miembros m ON m.conv = l.conv AND m.usuario = ? AND m.estado = 'activo' WHERE l.id = ?", (user_id, call_id)).fetchone()
    if not row or (row["iniciador"] != user_id and user_id not in json.loads(row["invitados"]) and user_id not in json.loads(row["participantes"])):
        return None
    if row["conv_tipo"] == "directo":
        other = next((u for u in row["pareja"].split(":") if u != user_id), user_id)
        name = chat.person(all_users, other)["nombre"]
    else:
        name = row["conv_nombre"]
    return {"id": row["id"], "nombre": name, "tipo": row["tipo"], "inicio": row["inicio"], "en_curso": row["id"] in calls,
            "idioma": calls[row["id"]].language if row["id"] in calls else None, "lineas": json.loads(row["transcripcion"] or "[]")}
