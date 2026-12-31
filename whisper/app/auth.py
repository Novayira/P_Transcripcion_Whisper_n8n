# In whisper/app/auth.py
# User accounts and sessions, kept in /shared/cuentas (only hashes: neither passwords nor session tokens).
# Forgotten administrator password: docker compose exec whisper python auth.py <usuario>
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

ACCOUNTS_DIR = "/shared/cuentas"
USERS_FILE = os.path.join(ACCOUNTS_DIR, "usuarios.json")
SESSIONS_FILE = os.path.join(ACCOUNTS_DIR, "sesiones.json")
COOKIE = "transcriptor_sesion"
SESSION_SECONDS = 30 * 24 * 3600
USERNAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9._@+-]{2,79}")
MIN_PASSWORD = 8
MAX_PENDING = 50          # registrations waiting for approval
MAX_FAILURES, BLOCK_SECONDS = 5, 60

lock = threading.RLock()
failures = {}             # username -> (failed attempts, time of the last one)
router = APIRouter()


# --- Storage ----------------------------------------------------------------

def read(path):
    # A damaged file must fail loudly: treating it as empty would let anybody create "the first account"
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def write(path, data):
    os.makedirs(ACCOUNTS_DIR, exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.chmod(path + ".tmp", 0o600)
    os.replace(path + ".tmp", path)


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1)
    return f"{salt}${digest.hex()}"


def check_password(password, stored):
    return hmac.compare_digest(hash_password(password, stored.split("$")[0]), stored)


DUMMY_HASH = hash_password(secrets.token_hex(8))  # same work when the user does not exist


def public(user):
    return {k: user[k] for k in ("id", "usuario", "nombre", "rol", "estado", "creado")}


def find(users, username):
    return next((u for u in users.values() if u["usuario"] == username), None)


# --- Sessions ---------------------------------------------------------------

def token_key(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def current_user(request):
    """Active user of the request's cookie, or None."""
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    with lock:
        session = read(SESSIONS_FILE).get(token_key(token))
        if not session or session["caduca"] < time.time():
            return None
        user = read(USERS_FILE).get(session["usuario"])
    return user if user and user["estado"] == "activa" else None


def open_session(request, response, user):
    token = secrets.token_urlsafe(32)
    with lock:
        sessions = {k: s for k, s in read(SESSIONS_FILE).items() if s["caduca"] > time.time()}
        sessions[token_key(token)] = {"usuario": user["id"], "caduca": time.time() + SESSION_SECONDS}
        write(SESSIONS_FILE, sessions)
    https = "https" in (request.url.scheme, request.headers.get("x-forwarded-proto"))
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="lax", secure=https)


def close_sessions(user_id, keep=None):
    with lock:
        write(SESSIONS_FILE, {k: s for k, s in read(SESSIONS_FILE).items() if s["usuario"] != user_id or k == keep})


def require_admin(request):
    if request.state.user["rol"] != "admin":
        raise HTTPException(403, "Solo el administrador puede gestionar las cuentas")


# --- Rules ------------------------------------------------------------------

def valid_password(password):
    if len(password) < MIN_PASSWORD:
        raise HTTPException(400, f"La contraseña debe tener al menos {MIN_PASSWORD} caracteres")
    return password


def check_limited(username, password, stored):
    """Password check that blocks a username for a minute after several failures."""
    with lock:
        count, last = failures.get(username, (0, 0))
        if time.time() - last > BLOCK_SECONDS:
            count = 0
        if count >= MAX_FAILURES:
            raise HTTPException(429, "Demasiados intentos. Espera un minuto y vuelve a probar")
        if len(failures) > 5000:
            failures.clear()
        failures[username] = (count + 1, time.time())  # counted before checking: parallel attempts cannot slip through
    if not check_password(password, stored):
        return False
    with lock:
        failures.pop(username, None)
    return True


# --- API --------------------------------------------------------------------

class Login(BaseModel):
    usuario: str = Field(max_length=80)
    clave: str = Field(max_length=200)


class Register(Login):
    nombre: str = Field(max_length=80)


class PasswordChange(BaseModel):
    actual: str = Field(max_length=200)
    nueva: str = Field(max_length=200)


class StateChange(BaseModel):
    activa: bool


@router.get("/api/sesion")
def session_status(request: Request):
    user = current_user(request)
    return {"usuario": public(user) if user else None, "primera": not read(USERS_FILE)}


@router.post("/api/sesion")
def login(body: Login, request: Request, response: Response):
    username = body.usuario.strip().lower()
    user = find(read(USERS_FILE), username)
    if not check_limited(username, body.clave, user["clave"] if user else DUMMY_HASH) or not user:
        raise HTTPException(401, "Usuario o contraseña incorrectos")
    if user["estado"] == "pendiente":
        raise HTTPException(403, "Tu cuenta todavía está pendiente: el administrador tiene que aprobarla")
    if user["estado"] != "activa":
        raise HTTPException(403, "Esta cuenta está desactivada. Habla con el administrador")
    open_session(request, response, user)
    return {"usuario": public(user)}


@router.delete("/api/sesion")
def logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE)
    if token:
        with lock:
            sessions = read(SESSIONS_FILE)
            if sessions.pop(token_key(token), None):
                write(SESSIONS_FILE, sessions)
    response.delete_cookie(COOKIE)
    return {"ok": True}


@router.post("/api/cuentas")
def register(body: Register, request: Request, response: Response):
    """The first account is the administrator; the others wait until the administrator approves them."""
    username, name = body.usuario.strip().lower(), " ".join(body.nombre.split())
    if not name:
        raise HTTPException(400, "Escribe tu nombre")
    if not USERNAME_PATTERN.fullmatch(username):
        raise HTTPException(400, "El usuario debe tener al menos 3 caracteres: letras sin tilde, números, punto, guion o un correo")
    hashed = hash_password(valid_password(body.clave))
    with lock:
        users = read(USERS_FILE)
        if find(users, username):
            raise HTTPException(409, "Ese usuario ya existe. Elige otro")
        if sum(u["estado"] == "pendiente" for u in users.values()) >= MAX_PENDING:
            raise HTTPException(429, "Hay demasiadas cuentas pendientes de aprobar. Habla con el administrador")
        first = not users
        user = {
            "id": secrets.token_hex(8), "usuario": username, "nombre": name, "clave": hashed,
            "rol": "admin" if first else "usuario", "estado": "activa" if first else "pendiente",
            "creado": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        }
        users[user["id"]] = user
        write(USERS_FILE, users)
    if first:
        open_session(request, response, user)
    return {"usuario": public(user)}


@router.put("/api/cuentas/yo/clave")
def change_password(body: PasswordChange, request: Request):
    user = request.state.user
    if not check_limited(user["usuario"], body.actual, user["clave"]):
        raise HTTPException(400, "La contraseña actual no es correcta")
    set_password(user["id"], valid_password(body.nueva))
    close_sessions(user["id"], keep=token_key(request.cookies[COOKIE]))
    return {"ok": True}


@router.get("/api/cuentas")
def list_accounts(request: Request):
    require_admin(request)
    return sorted((public(u) for u in read(USERS_FILE).values()), key=lambda u: (u["estado"] != "pendiente", u["creado"]))


def other_account(users, user_id, request):
    if user_id not in users:
        raise HTTPException(404, "Esa cuenta no existe")
    if user_id == request.state.user["id"]:
        raise HTTPException(400, "No puedes hacer esto con tu propia cuenta")
    return users[user_id]


@router.put("/api/cuentas/{user_id}")
def set_state(user_id: str, body: StateChange, request: Request):
    """Approve a pending account, or deactivate / reactivate one (its transcriptions are kept)."""
    require_admin(request)
    with lock:
        users = read(USERS_FILE)
        user = other_account(users, user_id, request)
        user["estado"] = "activa" if body.activa else "desactivada"
        write(USERS_FILE, users)
        if not body.activa:
            close_sessions(user_id)
    return public(user)


@router.delete("/api/cuentas/{user_id}")
def reject(user_id: str, request: Request):
    require_admin(request)
    with lock:
        users = read(USERS_FILE)
        if other_account(users, user_id, request)["estado"] != "pendiente":
            raise HTTPException(409, "Solo se pueden rechazar cuentas pendientes; esta puedes desactivarla")
        del users[user_id]
        write(USERS_FILE, users)
    return {"borrada": user_id}


@router.post("/api/cuentas/{user_id}/clave")
def reset_password(user_id: str, request: Request):
    """Forgotten password: returns a temporary one, shown only once to the administrator."""
    require_admin(request)
    other_account(read(USERS_FILE), user_id, request)
    return {"clave": temporary_password(user_id)}


def set_password(user_id, password):
    hashed = hash_password(password)
    with lock:
        users = read(USERS_FILE)
        users[user_id]["clave"] = hashed
        write(USERS_FILE, users)


def temporary_password(user_id):
    password = secrets.token_urlsafe(9)
    set_password(user_id, password)
    close_sessions(user_id)
    return password


if __name__ == "__main__":
    account = find(read(USERS_FILE), sys.argv[1].strip().lower()) if len(sys.argv) == 2 else None
    if not account:
        sys.exit("Uso: python auth.py <usuario>   (el usuario tiene que existir)")
    print(f"Nueva contraseña de {account['usuario']}: {temporary_password(account['id'])}")
