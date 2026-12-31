# In whisper/app/main.py
# Whisper transcription service: web interface, history, queue and the /transcribe API used by n8n.
import base64
import io
import json
import os
import queue
import re
import secrets
import shutil
import socket
import threading
import unicodedata
import time
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Literal, Optional
from urllib.parse import quote, urlsplit

from faster_whisper import WhisperModel, decode_audio
from docx import Document
from docx.shared import Pt, RGBColor
from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import numpy as np

import auth
import chat
import directo
import llamadas
import voces

# Speech-to-text model (faster-whisper: same Whisper models, run with CTranslate2 and 8-bit weights on the CPU)
MODEL_NAME = os.environ.get("WHISPER_MODEL", "base")
# beam 1 (greedy, like openai-whisper by default): measured 2x faster than 5 with the same accuracy
BEAM_SIZE = int(os.environ.get("WHISPER_BEAM", "1"))
MODEL_LABEL = f"{MODEL_NAME} · faster-whisper"
SAMPLE_RATE = 16000
HISTORY_DIR = "/shared/historial"
TXT_DIR = "/shared/transcripciones"
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".oga", ".opus", ".flac", ".webm", ".mp4", ".aac", ".wma", ".mkv", ".mov"}
ID_PATTERN = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")
ACTIVE_STATES = ("en_cola", "procesando")
# Local language model (Ollama container) that writes the meeting minutes
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://ollama:11434")
ACTA_MODEL = os.environ.get("ACTA_MODEL", "qwen3:4b-instruct")
N8N_URL = os.environ.get("N8N_URL", "http://n8n:5678")
EMAIL_PATTERN = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
# Audios are deleted this many days after being uploaded (the text, the minutes and the exports stay). 0 = never.
AUDIO_DAYS = max(0, int(os.environ.get("AUDIO_DIAS", "90") or 0))
# Words of each person that Whisper should know (names, clients, technical terms): see vocabulary()
VOCABULARY_MAX = 100

# This service runs as root but n8n (user "node") must be able to overwrite the same .txt files
os.umask(0)

def physical_cores():
    """One thread per real core: on a 4-core / 8-thread laptop, 8 threads made it 2.4 times slower than 4."""
    if os.environ.get("WHISPER_THREADS", "").isdigit():
        return int(os.environ["WHISPER_THREADS"])
    try:
        with open("/proc/cpuinfo") as f:
            cores, cpu = set(), {}
            for line in f:
                if ":" in line:
                    key, value = (x.strip() for x in line.split(":", 1))
                    cpu[key] = value
                elif cpu:
                    cores.add((cpu.get("physical id"), cpu.get("core id")))
                    cpu = {}
            if cpu:
                cores.add((cpu.get("physical id"), cpu.get("core id")))
        if len(cores) > 1 or (cores and None not in next(iter(cores))):
            return len(cores)
    except OSError:
        pass
    return max(1, (os.cpu_count() or 2) // 2)


# Downloaded once (from Hugging Face) into the whisper_storage volume; afterwards it works without Internet
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
WHISPER_THREADS = physical_cores()
# One worker (measured: two made every transcription twice as slow). The phrases of live calls share it with the
# audio files, and go first: the file being transcribed pauses between its 30-second windows (see process).
model = WhisperModel(MODEL_NAME, device="cpu", compute_type="int8", cpu_threads=WHISPER_THREADS,
                     download_root="/root/.cache/whisper/faster-whisper")

# Progress of the current job: seconds of audio already transcribed out of the total
progress = {"id": None, "done": 0, "total": 0, "started": None, "fase": None}

jobs: "queue.Queue[str]" = queue.Queue()
job_options = {}   # id -> {"word": bool, "done": threading.Event, "words": list}; only for /transcribe callers
store_lock = threading.Lock()
# Minutes requested from the web interface: their own queue, one at a time (Ollama uses all CPU cores)
acta_jobs: "queue.Queue[str]" = queue.Queue()
acta_progress = {"id": None, "started": None, "estimado": None, "fase": None}
# One request to the local model at a time (minutes or questions): two at once do not fit in RAM and both go slower
ia_lock = threading.Lock()
ia_task = {"que": None}   # "acta" or "pregunta": what the model is doing now, to tell whoever waits


# --- Storage ----------------------------------------------------------------
# Each transcription lives in /shared/historial/<id>/ (audio + datos.json);
# a plain-text copy is kept in /shared/transcripciones/ for people who browse the folder.

def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def entry_dir(entry_id):
    if not ID_PATTERN.match(entry_id):
        raise HTTPException(404, "Transcripción no encontrada")
    return os.path.join(HISTORY_DIR, entry_id)


def load_entry(entry_id):
    folder = entry_dir(entry_id)
    # On Windows the shared-data folder is mounted from the host and replacing datos.json is not instantaneous:
    # for a moment the file may be missing or half written. A few retries before giving up.
    for attempt in range(8):
        try:
            with open(os.path.join(folder, "datos.json"), encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            if not os.path.isdir(folder):
                break
            time.sleep(0.05)
    raise HTTPException(404, "Transcripción no encontrada")


def save_entry(entry):
    folder = entry_dir(entry["id"])
    tmp = os.path.join(folder, "datos.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(entry, f, ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(folder, "datos.json"))


def all_entries():
    entries = []
    if os.path.isdir(HISTORY_DIR):
        for name in os.listdir(HISTORY_DIR):
            if ID_PATTERN.match(name):
                try:
                    entries.append(load_entry(name))
                except (HTTPException, json.JSONDecodeError):
                    pass
    entries.sort(key=lambda e: e["creado"], reverse=True)
    return entries


def summary(entry):
    """Entry without the (possibly long) segment list, plus live progress."""
    data = {k: v for k, v in entry.items() if k != "segmentos"}
    data["vista_previa"] = entry.get("texto", "")[:200]
    if entry["estado"] == "procesando" and progress["id"] == entry["id"]:
        data["progreso"] = min(progress["done"] / progress["total"], 1) if progress["total"] else 0
        data["segundos_procesando"] = round(time.time() - progress["started"], 1)
        data["fase"] = progress["fase"]
    elif entry["estado"] == "en_cola":
        pending = list(jobs.queue)
        data["posicion_cola"] = pending.index(entry["id"]) + 1 if entry["id"] in pending else None
    if entry.get("acta_estado") == "generando" and acta_progress["id"] == entry["id"]:
        data["acta_segundos"] = round(time.time() - acta_progress["started"], 1)
        data["acta_estimado"] = acta_progress["estimado"]
        data["acta_fase"] = acta_progress["fase"]
    elif entry.get("acta_estado") == "en_cola":
        pending = list(acta_jobs.queue)
        data["acta_posicion"] = pending.index(entry["id"]) + 1 if entry["id"] in pending else None
    if entry.get("archivo_audio") and AUDIO_DAYS:
        data["audio_caduca"] = (datetime.fromisoformat(entry["creado"].replace("Z", "+00:00")) + timedelta(days=AUDIO_DAYS)
                                ).isoformat(timespec="seconds").replace("+00:00", "Z")
    return data


def base_name(filename):
    name = os.path.splitext(os.path.basename(filename or "audio"))[0].strip()
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name) or "audio"


def free_txt_name(name):
    """<name>.txt, or <name> (2).txt ... if it already exists."""
    candidate, n = f"{name}.txt", 2
    while os.path.exists(os.path.join(TXT_DIR, candidate)):
        candidate, n = f"{name} ({n}).txt", n + 1
    return candidate


def seg_text(s):
    """The fragment's text, with who says it in front when the voices were told apart."""
    return f"{s['hablante']}: {s['texto']}" if s.get("hablante") else s["texto"]


def plain_text(entry):
    return "\n".join(seg_text(s) for s in entry.get("segmentos", []) if s["texto"])


def write_txt(entry):
    os.makedirs(TXT_DIR, exist_ok=True)
    with open(os.path.join(TXT_DIR, entry["archivo_txt"]), "w", encoding="utf-8") as f:
        f.write(plain_text(entry) + "\n")


def create_entry(upload: UploadFile, language: str, origin: str, user: Optional[dict], opts: Optional[dict] = None,
                 extra: Optional[dict] = None):
    ext = os.path.splitext(upload.filename or "")[1].lower()
    if ext not in AUDIO_EXTENSIONS:
        ext = ".bin"
    entry_id = f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    folder = os.path.join(HISTORY_DIR, entry_id)
    os.makedirs(folder)
    with open(os.path.join(folder, "audio" + ext), "wb") as out:
        shutil.copyfileobj(upload.file, out, 1024 * 1024)

    name = base_name(upload.filename)
    with store_lock:
        entry = {
            "id": entry_id,
            "nombre": name,
            "archivo_original": upload.filename,
            "archivo_audio": "audio" + ext,
            # The web UI keeps every transcription; n8n writes (and overwrites) <name>.txt itself
            "archivo_txt": free_txt_name(name) if origin == "web" else f"{name}.txt",
            "origen": origin,
            # Owner; None = sent by n8n (or older than the accounts): only the administrator sees it
            "usuario": user["id"] if user else None,
            "idioma_solicitado": language,
            "idioma": None,
            "modelo": MODEL_LABEL,
            "estado": "en_cola",
            "error": None,
            "creado": now_iso(),
            "terminado": None,
            "modificado": None,
            "duracion": None,
            "segundos_proceso": None,
            "editado": False,
            "texto": "",
            "segmentos": [],
        }
        entry.update(extra or {})   # separar_voces, personas, acta_auto (web interface)
        save_entry(entry)
    if opts:
        job_options[entry_id] = opts  # registered before queuing so the worker always finds it
    jobs.put(entry_id)
    return entry


# --- Worker: one transcription at a time (Whisper uses all CPU cores) -------

def process(entry_id):
    opts = job_options.get(entry_id, {"word": False})
    try:
        entry = load_entry(entry_id)
    except HTTPException:
        return  # deleted while waiting in the queue
    entry["estado"] = "procesando"
    save_entry(entry)
    started = time.time()
    progress.update(id=entry_id, done=0, total=0, started=started)
    try:
        try:
            audio = decode_audio(os.path.join(entry_dir(entry_id), entry["archivo_audio"]), sampling_rate=SAMPLE_RATE)
        except Exception as exc:
            raise ValueError("Failed to load audio") from exc
        entry["duracion"] = round(len(audio) / SAMPLE_RATE, 1)
        save_entry(entry)
        progress["total"] = entry["duracion"]
        lang = entry["idioma_solicitado"]
        diarize = bool(entry.get("separar_voces")) and voces.available()
        segments, info = model.transcribe(
            audio,
            language=None if lang == "auto" else lang,
            beam_size=BEAM_SIZE,
            word_timestamps=opts["word"] or diarize,
            # Skips the silences: faster, and avoids text invented over silence or noise
            vad_filter=True,
            # The owner's own vocabulary (names, clients, terms): Whisper writes them right more often
            hotwords=hotwords(entry.get("usuario")),
        )
        found, words = [], []
        for s in segments:               # a generator: the audio is transcribed while iterating
            found.append({"inicio": round(s.start, 2), "fin": round(s.end, 2), "texto": s.text.strip()})
            if opts["word"] or diarize:
                words += [{"word": w.word.strip(), "start": w.start, "end": w.end} for w in s.words or []]
            progress["done"] = s.end
            # A live call goes first: the file waits (between its 30-second windows) while phrases are waiting
            while llamadas.pending:
                time.sleep(0.05)
        entry["idioma"] = info.language
        if diarize and words:
            progress["fase"] = "voces"
            try:
                people = voces.turns(audio, entry.get("personas") or None, WHISPER_THREADS)
                if people:
                    found = voces.fragments(words, people)
                    entry["hablantes"] = list(dict.fromkeys(f["hablante"] for f in found))
            except Exception as exc:   # the text is still useful without the voices
                print(f"voces {entry_id}: {exc}", flush=True)
                entry["aviso"] = "No se pudieron distinguir las voces: el texto se muestra sin separar"
        entry["segmentos"] = found
        entry["texto"] = plain_text(entry)
        if opts["word"]:
            opts["words"] = words
        entry["estado"] = "lista"
        if entry["origen"] == "web":
            write_txt(entry)
        if entry.get("acta_auto") and entry["texto"].strip():   # asked when uploading ("crear el acta al terminar")
            entry.update(acta_estado="en_cola", acta_error=None, acta_peticion={})
    except Exception as exc:  # keep the worker alive whatever happens
        entry["estado"] = "error"
        if "Failed to load audio" in str(exc):
            entry["error"] = "No se pudo leer el archivo. ¿Es un audio o vídeo válido?"
        else:
            entry["error"] = str(exc)[:500]
    finally:
        progress.update(id=None, done=0, total=0, started=None, fase=None)
    entry["terminado"] = now_iso()
    entry["segundos_proceso"] = round(time.time() - started, 1)
    if os.path.isdir(entry_dir(entry_id)):
        save_entry(entry)
        if entry.get("acta_estado") == "en_cola" and entry_id not in acta_jobs.queue:
            acta_jobs.put(entry_id)


# --- Live transcription of calls (llamadas.py sends each phrase here) --------------

# Text Whisper is known to make up over noise or silence (it learnt it from subtitled videos)
INVENTED = re.compile(r"subt[ií]tul|amara\.org|suscr[ií]b|gracias por ver|thanks for watching|www\.|\.com\b", re.I)


FIRST_PROMPT = {"es": "Hola, buenos días. Empezamos la reunión.", "en": "Hello, good morning. Let's start the meeting."}


def transcribe_phrase(pcm, language, previous, user_id=None):
    """One phrase of one person (16 kHz, 16-bit mono PCM) -> its text; '' if nothing was really said.
    language "auto": Whisper guesses it for each phrase (less reliable with short phrases)."""
    started = time.time()
    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    if language == "auto":
        language = None
    elif language not in model.supported_languages:
        language = "es"
    seconds = len(audio) / SAMPLE_RATE
    segments, _ = model.transcribe(
        audio, language=language, beam_size=BEAM_SIZE, vad_filter=True, without_timestamps=True,
        condition_on_previous_text=False,
        # A single pass: when unsure, Whisper retries up to 5 times and a phrase could take 20 s instead of 1.
        # What comes out unsure is dropped below. The token limit stops a made-up loop (speech is ~4 tokens/s).
        temperature=0.0, max_new_tokens=int(20 + seconds * 10),
        # The person's previous phrase helps with names and with the continuity of the sentence; before the first one,
        # a punctuated sentence makes Whisper write with capitals and punctuation from the start
        initial_prompt=previous[-200:] or FIRST_PROMPT.get(language),
        hotwords=hotwords(user_id))
    words = []
    for s in segments:
        # Whisper's own rule for silence, and a too repetitive text is a made-up loop
        if (s.no_speech_prob > 0.6 and s.avg_logprob < -1.0) or s.compression_ratio > 2.4 or INVENTED.search(s.text):
            continue
        words.append(s.text.strip())
    took = time.time() - started
    if took > 3:
        print(f"llamada: {seconds:.1f} s de voz tardaron {took:.1f} s en transcribirse", flush=True)
    return " ".join(w for w in words if w).strip()


llamadas.transcriber = transcribe_phrase


# --- Vocabulary of each person ----------------------------------------------

def vocabulary_path(user_id):
    return os.path.join(auth.ACCOUNTS_DIR, f"{user_id}-vocabulario.json")


def vocabulary(user_id):
    try:
        with open(vocabulary_path(user_id), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def hotwords(user_id):
    """The words as Whisper takes them (faster-whisper "hotwords"); None without vocabulary."""
    words = vocabulary(user_id) if user_id else []
    return ", ".join(words) or None


# --- Audios deleted after AUDIO_DAYS ----------------------------------------

def expire_audios():
    """Deletes the audio of transcriptions older than AUDIO_DAYS; the text, the minutes and the .txt stay."""
    if not AUDIO_DAYS:
        return 0
    limit, deleted = datetime.now(timezone.utc) - timedelta(days=AUDIO_DAYS), 0
    for entry in all_entries():
        if not entry.get("archivo_audio") or entry["estado"] in ACTIVE_STATES:
            continue
        if datetime.fromisoformat(entry["creado"].replace("Z", "+00:00")) > limit:
            continue
        with store_lock:
            try:
                entry = load_entry(entry["id"])
            except HTTPException:
                continue
            try:
                os.remove(os.path.join(entry_dir(entry["id"]), entry["archivo_audio"]))
            except FileNotFoundError:
                pass
            entry.update(archivo_audio=None, audio_borrado=now_iso())
            save_entry(entry)
            deleted += 1
    return deleted


def audio_cleaner():
    while True:
        try:
            n = expire_audios()
            if n:
                print(f"Audios de más de {AUDIO_DAYS} días borrados: {n}", flush=True)
        except Exception as exc:  # keep trying next time
            print(f"borrado de audios: {exc}", flush=True)
        time.sleep(6 * 3600)


def worker():
    while True:
        entry_id = jobs.get()
        try:
            process(entry_id)
        finally:
            if entry_id in job_options:
                job_options[entry_id]["done"].set()


@asynccontextmanager
async def lifespan(app):
    os.makedirs(HISTORY_DIR, exist_ok=True)
    os.makedirs(TXT_DIR, exist_ok=True)
    for name in os.listdir(TXT_DIR):  # files written by earlier versions were read-only for n8n
        try:
            os.chmod(os.path.join(TXT_DIR, name), 0o666)
        except OSError:
            pass
    # Resume jobs that were pending when the service stopped
    for entry in sorted(all_entries(), key=lambda e: e["creado"]):
        if entry["estado"] in ACTIVE_STATES:
            entry["estado"] = "en_cola"
            save_entry(entry)
            jobs.put(entry["id"])
        if entry.get("acta_estado") in ("en_cola", "generando"):
            entry["acta_estado"] = "en_cola"
            save_entry(entry)
            acta_jobs.put(entry["id"])
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=acta_worker, daemon=True).start()
    threading.Thread(target=audio_cleaner, daemon=True).start()
    yield


app = FastAPI(title="Transcriptor Whisper", lifespan=lifespan)
app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(llamadas.router)
app.include_router(directo.router)


# --- Access control: everything needs a session except what is listed here ---

PUBLIC = {("GET", "/"), ("GET", "/api/estado"), ("GET", "/api/sesion"), ("POST", "/api/sesion"),
          ("DELETE", "/api/sesion"), ("POST", "/api/cuentas"), ("GET", "/manifest.webmanifest"), ("GET", "/sw.js")}
N8N_ROUTES = re.compile(r"/transcribe|/api/transcripciones/[^/]+/acta")
ENTRY_ROUTES = re.compile(r"/api/transcripciones/([^/]+)")


def is_n8n(request):
    """The n8n container has no account: it is recognised by its address in the internal Docker network
    (requests from outside always arrive with the address of the Docker gateway)."""
    try:
        return request.client.host == socket.gethostbyname(urlsplit(N8N_URL).hostname)
    except OSError:
        return False


def owns(user, entry):
    owner = entry.get("usuario")
    return owner == user["id"] or (owner is None and user["rol"] == "admin")


def shared_with(user, entry):
    """Shared in a chat or group the user is active in (see share_entry): they may read it, not change it."""
    convs = entry.get("compartida") or []
    if not convs:
        return False
    with chat.database() as db:
        return db.execute(f"SELECT 1 FROM miembros WHERE usuario = ? AND estado = 'activo' AND conv IN ({','.join('?' * len(convs))})",
                          (user["id"], *convs)).fetchone() is not None


def can_see(user, entry):
    return owns(user, entry) or shared_with(user, entry)


def authorize(request):
    """None if the request may continue; otherwise the error response."""
    path, method = request.scope["path"], request.method
    request.state.user = None
    if (method, path) in PUBLIC or path.startswith("/static/"):
        return None
    user = request.state.user = auth.current_user(request)
    if not user:
        if method == "POST" and N8N_ROUTES.fullmatch(path) and is_n8n(request):
            return None
        return JSONResponse({"detail": "Tienes que iniciar sesión"}, 401)
    match = ENTRY_ROUTES.match(path)
    if match:
        try:
            entry = load_entry(match.group(1))
        except HTTPException:
            entry = None
        if entry and owns(user, entry):
            return None
        if not entry or not shared_with(user, entry):  # same answer as if it did not exist
            return JSONResponse({"detail": "Transcripción no encontrada"}, 404)
        if method != "GET" and not (method == "POST" and path.endswith("/preguntar")):  # asking changes nothing
            return JSONResponse({"detail": "Solo quien creó esta transcripción puede cambiarla"}, 403)
    return None


@app.middleware("http")
async def access_control(request: Request, call_next):
    return await run_in_threadpool(authorize, request) or await call_next(request)


# --- API for n8n (response format unchanged) --------------------------------

@app.post("/transcribe")
def transcribe(
    request: Request,
    file: UploadFile = File(...),
    transcriptType: Literal["segment", "word"] = Query("segment"),
    returnTimestamps: bool = Query(False),
    # Language code (e.g. "es", "en"); "auto" lets Whisper detect it from the first 30 s
    language: str = Query("es"),
    # Shown in the history: "formulario", "carpeta"...
    origen: str = Query("api"),
):
    opts = {"word": transcriptType == "word", "done": threading.Event(), "words": None}
    entry = create_entry(file, language.lower(), origen[:20], request.state.user, opts)
    try:
        opts["done"].wait()
    finally:
        job_options.pop(entry["id"], None)
    entry = load_entry(entry["id"])
    if entry["estado"] != "lista":
        raise HTTPException(500, entry["error"] or "Error al transcribir")

    response = {"language": entry["idioma"], "id": entry["id"]}
    if transcriptType == "segment":
        response["transcription"] = " ".join(s["texto"] for s in entry["segmentos"])
        if returnTimestamps:
            response["timestamps"] = [
                {"start": s["inicio"], "end": s["fin"], "text": s["texto"]} for s in entry["segmentos"]
            ]
    else:
        words = opts["words"] or [
            {"word": s["texto"], "start": s["inicio"], "end": s["fin"]} for s in entry["segmentos"]
        ]
        response["transcription"] = " ".join(w["word"] for w in words)
        if returnTimestamps:
            response["timestamps"] = words
    return response


# --- API for the web interface ----------------------------------------------

@app.get("/api/estado")
def status():
    # Only transcriptions made with the current model tell how fast this computer is now
    done = [e for e in all_entries() if e["estado"] == "lista" and e.get("duracion") and e.get("segundos_proceso")
            and e.get("modelo") == MODEL_LABEL]
    ratio = sum(e["segundos_proceso"] for e in done) / sum(e["duracion"] for e in done) if done else 0.1
    return {"modelo": MODEL_LABEL, "en_cola": jobs.qsize(), "procesando": progress["id"], "ratio": round(ratio, 3),
            "audio_dias": AUDIO_DAYS, "voces": voces.available()}


class Vocabulary(BaseModel):
    palabras: List[str] = Field(max_length=VOCABULARY_MAX)


@app.get("/api/vocabulario")
def get_vocabulary(request: Request):
    return {"palabras": vocabulary(request.state.user["id"]), "max": VOCABULARY_MAX}


@app.put("/api/vocabulario")
def set_vocabulary(body: Vocabulary, request: Request):
    words = list(dict.fromkeys(" ".join(w.split())[:60] for w in body.palabras if w.strip()))
    os.makedirs(auth.ACCOUNTS_DIR, exist_ok=True)
    write_json(vocabulary_path(request.state.user["id"]), words)
    return {"palabras": words, "max": VOCABULARY_MAX}


def conversation_names(conv_ids, user):
    """{conv id: name as this user sees it} (a one-to-one chat is called by the other person's name)."""
    if not conv_ids:
        return {}
    users = auth.read(auth.USERS_FILE)
    with chat.database() as db:
        rows = db.execute(f"SELECT * FROM conversaciones WHERE id IN ({','.join('?' * len(conv_ids))})", tuple(conv_ids)).fetchall()
    names = {}
    for r in rows:
        if r["tipo"] == "directo":
            other = next((u for u in r["pareja"].split(":") if u != user["id"]), user["id"])
            names[r["id"]] = chat.person(users, other)["nombre"]
        else:
            names[r["id"]] = r["nombre"]
    return names


def for_user(data, entry, user, users=None):
    """Adds what depends on who asks: whether it is theirs, who shared it, or where they shared it."""
    data["mia"] = owns(user, entry)
    if data["mia"]:
        names = conversation_names(entry.get("compartida") or [], user)
        data["compartida_en"] = [{"id": c, "nombre": names[c]} for c in entry.get("compartida") or [] if c in names]
    else:
        data["compartida_por"] = chat.person(users or auth.read(auth.USERS_FILE), entry.get("usuario"))["nombre"]
    return data


@app.get("/api/transcripciones")
def list_entries(request: Request):
    user, users = request.state.user, auth.read(auth.USERS_FILE)
    return [for_user(summary(e), e, user, users) for e in all_entries() if can_see(user, e)]


@app.post("/api/transcripciones")
def upload(request: Request, file: UploadFile = File(...), idioma: str = Form("es"),
           separar_voces: bool = Form(False), personas: int = Form(0, ge=0, le=voces.MAX_PEOPLE), acta: bool = Form(False)):
    extra = {"separar_voces": separar_voces and voces.available(), "personas": personas or None, "acta_auto": acta}
    entry = create_entry(file, idioma.lower(), "web", request.state.user, extra=extra)
    return for_user(summary(entry), entry, request.state.user)


@app.get("/api/transcripciones/{entry_id}")
def get_entry(entry_id: str, request: Request):
    entry = load_entry(entry_id)
    data = for_user(summary(entry), entry, request.state.user)
    data["segmentos"] = entry["segmentos"]
    return data


def fold(text):
    """Lower case and without accents, to search "reunion" and find "Reunión"."""
    return "".join(c for c in unicodedata.normalize("NFD", text.lower()) if unicodedata.category(c) != "Mn")


def acta_text(acta):
    """The minutes as plain lines, to search in them."""
    out = []
    def walk(value):
        if isinstance(value, str):
            out.append(value)
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, dict):
            for k, v in value.items():
                if k not in ("segundos_ia", "partes", "generada", "modelo"):
                    walk(v)
    walk(acta or {})
    return "\n".join(out)


def saved_acta(entry):
    """The minutes of an entry (acta.json), or None: datos.json only says whether there are any."""
    if not entry.get("acta"):
        return None
    try:
        return load_acta(entry["id"])
    except HTTPException:
        return None


def snippet(text, folded, first):
    """~160 characters around the first match (same length in text and folded: NFD only removes marks)."""
    start = max(0, first - 50)
    start = text.rfind(" ", 0, start) + 1 if start else 0
    end = text.find(" ", first + 110)
    end = len(text) if end < 0 else end
    return ("…" if start else "") + text[start:end].strip() + ("…" if end < len(text) else "")


@app.get("/api/buscar")
def search(request: Request, q: str = Query(..., min_length=2, max_length=200)):
    """Transcriptions whose name, text or minutes have every word of q (in any order; accents and capitals ignored)."""
    words = fold(q).split()
    user, users, found = request.state.user, auth.read(auth.USERS_FILE), []
    for entry in all_entries():
        if not can_see(user, entry) or entry["estado"] != "lista":
            continue
        fields = [("nombre", entry["nombre"]), ("texto", entry.get("texto") or ""), ("acta", acta_text(saved_acta(entry)))]
        folded = {k: fold(v) for k, v in fields}
        if not all(any(w in folded[k] for k, _ in fields) for w in words):
            continue
        place, text, first = None, "", -1
        for k, v in fields[1:]:                        # where to show it: the text first, then the minutes
            positions = [folded[k].find(w) for w in words if w in folded[k]]
            if positions:
                place, text, first = k, v, min(positions)
                break
        data = for_user(summary(entry), entry, user, users)
        data.pop("texto", None)
        data["coincide_en"] = place or "nombre"
        if place and len(fold(text)) == len(text):
            data["fragmento"] = snippet(text, folded[place], first)
        elif place:                                    # unusual characters: show the start of the line
            line = next((l for l in text.splitlines() if any(w in fold(l) for w in words)), "")
            data["fragmento"] = line[:200]
        found.append(data)
    return {"palabras": words, "resultados": found}


class ShareRequest(BaseModel):
    conv: str = Field(max_length=40)


@app.post("/api/transcripciones/{entry_id}/compartir")
def share_entry(entry_id: str, body: ShareRequest, request: Request):
    """Shares it (read only: text, audio, minutes and downloads) with a chat or group, with a message there."""
    user = request.state.user
    with store_lock:
        entry = load_entry(entry_id)
        if entry["estado"] != "lista":
            raise HTTPException(409, "La transcripción aún no está lista")
        with chat.database() as db:
            chat.can_write(db, body.conv, user["id"])
        convs = entry.setdefault("compartida", [])
        if body.conv not in convs:
            convs.append(body.conv)
            save_entry(entry)
    chat.share_message(body.conv, user["id"], {"id": entry_id, "nombre": entry["nombre"], "acta": bool(entry.get("acta"))})
    return get_entry(entry_id, request)


@app.delete("/api/transcripciones/{entry_id}/compartir/{conv}")
def unshare_entry(entry_id: str, conv: str, request: Request):
    with store_lock:
        entry = load_entry(entry_id)
        if conv in (entry.get("compartida") or []):
            entry["compartida"].remove(conv)
            save_entry(entry)
    return get_entry(entry_id, request)


class EntryUpdate(BaseModel):
    nombre: Optional[str] = None
    segmentos: Optional[List[str]] = None
    hablantes: Optional[Dict[str, str]] = None   # {"Persona 1": "Ana"}: renames everybody's fragments at once


@app.put("/api/transcripciones/{entry_id}")
def update_entry(entry_id: str, changes: EntryUpdate, request: Request):
    with store_lock:
        entry = load_entry(entry_id)
        if entry["estado"] != "lista":
            raise HTTPException(409, "Solo se puede editar una transcripción terminada")
        if changes.nombre is not None and changes.nombre.strip():
            entry["nombre"] = changes.nombre.strip()[:200]
        if changes.segmentos is not None:
            if len(changes.segmentos) != len(entry["segmentos"]):
                raise HTTPException(400, "El número de fragmentos no coincide")
            for seg, text in zip(entry["segmentos"], changes.segmentos):
                seg["texto"] = " ".join(text.split())
            entry["texto"] = plain_text(entry)
            entry["editado"] = True
            write_txt(entry)
        if changes.hablantes:
            names = {old: " ".join(new.split())[:60] for old, new in changes.hablantes.items() if new.strip()}
            final = [names.get(h, h) for h in entry.get("hablantes") or []]
            if len(set(final)) < len(final):
                raise HTTPException(400, "Dos personas no pueden tener el mismo nombre")
            for seg in entry["segmentos"]:
                if seg.get("hablante") in names:
                    seg["hablante"] = names[seg["hablante"]]
            entry["hablantes"] = [names.get(h, h) for h in entry.get("hablantes") or []]
            entry["texto"] = plain_text(entry)
            write_txt(entry)
        entry["modificado"] = now_iso()
        save_entry(entry)
    return get_entry(entry_id, request)


@app.delete("/api/transcripciones/{entry_id}")
def delete_entry(entry_id: str):
    with store_lock:
        entry = load_entry(entry_id)
        if entry["estado"] == "procesando":
            raise HTTPException(409, "Se está transcribiendo ahora mismo; espera a que termine")
        shutil.rmtree(entry_dir(entry_id))
        try:
            os.remove(os.path.join(TXT_DIR, entry["archivo_txt"]))
        except FileNotFoundError:
            pass
    return {"borrado": entry_id}


@app.get("/api/transcripciones/{entry_id}/audio")
def get_audio(entry_id: str):
    entry = load_entry(entry_id)
    if not entry.get("archivo_audio"):           # transcription of a call: there is no recording
        raise HTTPException(404, "Esta transcripción no tiene audio")
    return FileResponse(os.path.join(entry_dir(entry_id), entry["archivo_audio"]))


@app.post("/api/llamadas/{call_id}/historial")
def call_to_history(call_id: str, request: Request, zona: int = Query(0, ge=-900, le=900)):
    """Turns a finished call's live transcription into a transcription of the user's history (without audio),
    so it can be read, edited, exported and turned into minutes like any other. Asking again opens the same one."""
    user = request.state.user
    data = llamadas.transcript(call_id[:40], user["id"])
    if not data:
        raise HTTPException(404, "Llamada no encontrada")
    if data["en_curso"]:
        raise HTTPException(409, "La llamada sigue en curso: podrás abrir la transcripción cuando termine")
    if not data["lineas"]:
        raise HTTPException(400, "Esta llamada no se transcribió")
    with store_lock:
        segments = [{"inicio": l["t"], "fin": round(l["t"] + l["d"], 2), "texto": f"{l['nombre']}: {l['texto']}"} for l in data["lineas"]]
        for e in all_entries():
            if e.get("llamada") == call_id and e.get("usuario") == user["id"]:
                # Phrases transcribed after it was opened are added, unless the user has already changed it
                if len(e["segmentos"]) != len(segments) and not e.get("editado") and not e.get("acta") and not e.get("acta_estado"):
                    e.update(segmentos=segments, duracion=max(s["fin"] for s in segments))
                    e["texto"] = plain_text(e)
                    save_entry(e)
                    write_txt(e)
                return summary(e)
        # zona: the browser's getTimezoneOffset() (this service runs in UTC), so the name shows the user's own time
        when = datetime.fromisoformat(data["inicio"].replace("Z", "+00:00")).astimezone(timezone(timedelta(minutes=-zona)))
        name = f"Llamada con {data['nombre']} {when:%d-%m-%Y %H.%M}"
        entry_id = f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
        os.makedirs(os.path.join(HISTORY_DIR, entry_id))
        entry = {
            "id": entry_id, "nombre": name, "archivo_original": f"{call_kind(data['tipo'])} del {when:%d/%m/%Y %H:%M}",
            "archivo_audio": None, "archivo_txt": free_txt_name(base_name(name)), "origen": "llamada", "llamada": call_id,
            "usuario": user["id"], "idioma_solicitado": "es", "idioma": None, "modelo": f"{MODEL_LABEL} · en directo",
            "estado": "lista", "error": None, "creado": now_iso(), "terminado": now_iso(), "modificado": None,
            "duracion": max(s["fin"] for s in segments), "segundos_proceso": None, "editado": False,
            "texto": "", "segmentos": segments,
        }
        entry["texto"] = plain_text(entry)
        save_entry(entry)
        write_txt(entry)
    return summary(entry)


def call_kind(tipo):
    return "Videollamada" if tipo == "video" else "Llamada de voz"


def srt_time(seconds):
    ms = int(round(seconds * 1000))
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def short_time(seconds):
    s = int(seconds)
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60}:{s % 60:02}"


def build_docx(entry):
    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(11)
    doc.add_heading(entry["nombre"], level=1)
    created = datetime.fromisoformat(entry["creado"].replace("Z", "+00:00"))
    info = doc.add_paragraph().add_run(
        f"Transcrito el {created:%d/%m/%Y} (hora UTC {created:%H:%M})"
        + (f" · Duración {short_time(entry['duracion'])}" if entry.get("duracion") else "")
        + (f" · Idioma: {entry['idioma']}" if entry.get("idioma") else "")
    )
    info.font.size, info.font.color.rgb = Pt(9), RGBColor(0x6B, 0x72, 0x80)
    for seg in entry["segmentos"]:
        if not seg["texto"]:
            continue
        p = doc.add_paragraph()
        mark = p.add_run(f"[{short_time(seg['inicio'])}]  ")
        mark.font.size, mark.font.color.rgb = Pt(9), RGBColor(0x6B, 0x72, 0x80)
        if seg.get("hablante"):
            p.add_run(f"{seg['hablante']}: ").bold = True
        p.add_run(seg["texto"])
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


@app.get("/api/transcripciones/{entry_id}/exportar")
def export(entry_id: str, formato: Literal["txt", "srt", "docx"] = Query("txt")):
    entry = load_entry(entry_id)
    if entry["estado"] != "lista":
        raise HTTPException(409, "La transcripción aún no está lista")
    if formato == "txt":
        body, media = (plain_text(entry) + "\n").encode("utf-8"), "text/plain; charset=utf-8"
    elif formato == "srt":
        segments = [s for s in entry["segmentos"] if s["texto"]]
        blocks = [
            f"{i}\n{srt_time(s['inicio'])} --> {srt_time(s['fin'])}\n{seg_text(s)}\n"
            for i, s in enumerate(segments, 1)
        ]
        body, media = "\n".join(blocks).encode("utf-8"), "application/x-subrip; charset=utf-8"
    else:
        body = build_docx(entry)
        media = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    return download(body, media, f"{entry['nombre']}.{formato}")


def download(body, media, filename):
    ascii_name = filename.encode("ascii", "replace").decode().replace("?", "_").replace('"', "_")
    disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
    return Response(body, media_type=media, headers={"Content-Disposition": disposition})


# --- Meeting minutes (written by the n8n "acta" workflow with Ollama) -------
# Stored as acta.json next to the transcription; deleting the transcription deletes it too.

class Bloque(BaseModel):
    tema: str
    resumen: str = ""


class Tarea(BaseModel):
    tarea: str
    responsable: str = "Sin asignar"
    fecha_limite: str = "Sin fecha"


class Acta(BaseModel):
    titulo: str
    resumen_ejecutivo: str = ""
    participantes: List[str] = []
    bloques: List[Bloque] = []
    puntos_clave: List[str] = []
    decisiones: List[str] = []
    tareas: List[Tarea] = []
    segundos_ia: Optional[float] = None
    partes: Optional[int] = None          # long meetings: in how many parts it was summed up


def load_acta(entry_id):
    try:
        with open(os.path.join(entry_dir(entry_id), "acta.json"), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        raise HTTPException(404, "Esta transcripción no tiene acta")


def write_json(path, data):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)


def store_acta(entry_id, data):
    acta = Acta.model_validate(data).model_dump()
    acta["creado"] = now_iso()
    with store_lock:
        entry = load_entry(entry_id)
        write_json(os.path.join(entry_dir(entry_id), "acta.json"), acta)
        entry.update(acta=True, acta_estado=None, acta_error=None)
        save_entry(entry)


def set_acta_state(entry_id, state, error=None):
    with store_lock:
        entry = load_entry(entry_id)
        entry.update(acta_estado=state, acta_error=error)
        save_entry(entry)


@app.post("/api/transcripciones/{entry_id}/acta")
def save_acta(entry_id: str, body: dict = Body(...)):
    """Called by n8n. Returns the same body so the flow can keep using its fields (markdown...)."""
    store_acta(entry_id, body)
    return body


# Same instructions as the "Preparar petición a la IA" node of workflow/acta-reunion.json:
# if you change one, change the other so both ways give the same minutes.
ACTA_SYSTEM = """Eres un secretario de actas profesional. Recibirás la transcripción automática de una reunión.
La transcripción puede tener errores de reconocimiento de voz. Si una línea empieza por un nombre o por «Persona N:»,
es quien habla; si no, no se sabe quién habla.
Redacta el acta EN ESPAÑOL a partir de la transcripción, sin inventar nada que no aparezca en ella.

- titulo: título breve y descriptivo de la reunión.
- resumen_ejecutivo: de 3 a 5 frases con lo esencial (qué se trató y qué se decidió).
- participantes: nombres de las personas que hablan o se mencionan como asistentes. Lista vacía si no se sabe.
- bloques: los temas tratados, en orden cronológico; cada uno con un resumen de 1 a 3 frases.
- puntos_clave: ideas, datos o cifras importantes.
- decisiones: acuerdos tomados. Lista vacía si no hay.
- tareas: acciones pendientes o compromisos. "responsable" es la persona que se compromete o a quien se encarga,
  solo si se dice; si no, "Sin asignar". "fecha_limite" es el plazo dicho (tal cual, p. ej. "el viernes"); si no, "Sin fecha".

Sé conciso y no repitas frases ni información entre apartados. Responde solo con el JSON."""


def _txt(max_len):
    return {"type": "string", "maxLength": max_len}


def _list(max_items, items=None):
    return {"type": "array", "items": items or _txt(250), "maxItems": max_items}


def _obj(props):
    return {"type": "object", "properties": props, "required": list(props)}


# maxLength / maxItems are enforced by Ollama while generating: small models sometimes repeat
# the same sentence forever, and these limits guarantee that the answer ends
ACTA_SCHEMA = _obj({
    "titulo": _txt(120),
    "resumen_ejecutivo": _txt(900),
    "participantes": _list(20, _txt(60)),
    "bloques": _list(12, _obj({"tema": _txt(100), "resumen": _txt(500)})),
    "puntos_clave": _list(12),
    "decisiones": _list(10),
    "tareas": _list(15, _obj({"tarea": _txt(250), "responsable": _txt(60), "fecha_limite": _txt(60)})),
})
ACTA_MAX_CTX = int(os.environ.get("ACTA_CONTEXTO_TOKENS", "32768"))   # more than this: summed up in parts


def acta_tokens(text):
    """Rough size of the request (≈ 3 characters per token + instructions + answer)."""
    return len(text) // 3 + 4000


# Long meetings: the transcription is summed up in parts that fit the model, and then the parts are joined
ACTA_PART = int(os.environ.get("ACTA_TROZO_TOKENS", "9000"))      # tokens of transcription per part
ACTA_MAX_TOTAL = 400000                                             # ~10 h of conversation
ACTA_MERGE = """Eres un secretario de actas profesional. Una reunión larga se ha resumido por partes consecutivas.
Recibirás, en JSON y en orden, el acta de cada parte. Únelas en un acta única de toda la reunión, EN ESPAÑOL,
sin inventar nada que no aparezca en ellas:

- titulo: título breve de la reunión completa.
- resumen_ejecutivo: de 3 a 6 frases con lo esencial de toda la reunión.
- participantes: todas las personas, sin repetir.
- bloques: los temas en orden cronológico; une los que sean el mismo tema aunque aparezcan en varias partes.
- puntos_clave, decisiones y tareas: todos los de las partes, sin repetir los que digan lo mismo.

Sé conciso. Responde solo con el JSON."""


def ask_ollama(system, user, tokens):
    """One request to the local model with the minutes' JSON schema -> (dict, seconds the model took)."""
    body = {
        "model": ACTA_MODEL,
        "stream": False,
        "format": ACTA_SCHEMA,
        # Qwen's recommended sampling + anti-repetition; num_predict is a last safety stop
        "options": {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "repeat_penalty": 1.1, "num_predict": 3000,
                    "num_ctx": max(4096, -(-tokens // 2048) * 2048)},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", json.dumps(body).encode("utf-8"),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=3600) as res:
        answer = json.load(res)
    return json.loads(answer["message"]["content"]), answer.get("total_duration", 0) / 1e9


def acta_parts(entry):
    """The transcription in parts of about ACTA_PART tokens, cut between fragments: [(first second, last second, text)]."""
    parts, lines, size, first = [], [], 0, None
    for seg in entry.get("segmentos", []):
        if not seg["texto"]:
            continue
        line = seg_text(seg)
        if lines and size + len(line) // 3 > ACTA_PART:
            parts.append((first, last, "\n".join(lines)))
            lines, size = [], 0
        if not lines:
            first = seg["inicio"]
        lines.append(line)
        size += len(line) // 3 + 1
        last = seg["fin"]
    if lines:
        parts.append((first, last, "\n".join(lines)))
    return parts


def acta_estimate(text):
    """Seconds, measured on a mid-range laptop CPU: reads ~15 tokens/s (+ ~650 of instructions), writes ~750 at ~4/s."""
    tokens = len(text) / 3
    if tokens + 4000 <= ACTA_MAX_CTX:
        return round((tokens + 650) / 15 + 190)
    parts = -(-tokens // ACTA_PART)
    return round(tokens / 15 + parts * (650 / 15 + 190) + (parts * 800 + 650) / 15 + 190)


def generate_acta(entry_id):
    entry = load_entry(entry_id)
    request = entry.get("acta_peticion") or {}
    text = plain_text(entry)
    header = ""
    if request.get("titulo"):
        header += f"Título indicado por el usuario: {request['titulo']}\n"
    if request.get("participantes"):
        header += f"Participantes indicados por el usuario: {request['participantes']}\n"
    parts = acta_parts(entry) if acta_tokens(text) > ACTA_MAX_CTX else []
    if len(parts) < 2:
        data, seconds = ask_ollama(ACTA_SYSTEM, header + f"\n<transcripcion>\n{text}\n</transcripcion>", acta_tokens(text))
    else:
        partial, seconds = [], 0
        for i, (a, b, chunk) in enumerate(parts, 1):
            acta_progress["fase"] = f"Parte {i} de {len(parts)}"
            note = (f"Esta es la parte {i} de {len(parts)} de una reunión larga (del minuto {int(a // 60)} al {int(b // 60)}). "
                    "Redacta el acta solo de esta parte.\n")
            data, took = ask_ollama(ACTA_SYSTEM, header + note + f"\n<transcripcion>\n{chunk}\n</transcripcion>", acta_tokens(chunk))
            partial.append(data)
            seconds += took
        acta_progress["fase"] = "Uniendo las partes"
        joined = json.dumps(partial, ensure_ascii=False)
        data, took = ask_ollama(ACTA_MERGE, header + f"\n<actas_por_partes>\n{joined}\n</actas_por_partes>", acta_tokens(joined))
        seconds += took
        data["partes"] = len(parts)
    data["segundos_ia"] = round(seconds)
    store_acta(entry_id, data)


def acta_worker():
    while True:
        entry_id = acta_jobs.get()
        try:
            entry = load_entry(entry_id)
        except HTTPException:
            continue  # deleted while waiting
        acta_progress.update(id=entry_id, started=time.time(), estimado=acta_estimate(plain_text(entry)), fase=None)
        try:
            with ia_lock:
                ia_task["que"] = "acta"
                set_acta_state(entry_id, "generando")
                generate_acta(entry_id)
        except HTTPException:
            pass  # deleted while generating
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            message = ("No se pudo conectar con la IA (Ollama). Comprueba que el transcriptor está arrancado con 2-INICIAR.bat."
                       if not isinstance(exc, urllib.error.HTTPError) else f"La IA ha dado un error: {exc.read()[:300].decode('utf-8', 'replace')}")
            print(f"acta {entry_id}: {reason}", flush=True)
            set_acta_state_safe(entry_id, message)
        except Exception as exc:  # keep the worker alive whatever happens
            set_acta_state_safe(entry_id, f"No se pudo crear el acta: {str(exc)[:300]}")
        finally:
            ia_task["que"] = None
            acta_progress.update(id=None, started=None, estimado=None, fase=None)


def set_acta_state_safe(entry_id, error):
    try:
        set_acta_state(entry_id, "error", error)
    except HTTPException:
        pass


class ActaRequest(BaseModel):
    titulo: str = ""
    participantes: str = ""


@app.post("/api/transcripciones/{entry_id}/acta/generar")
def request_acta(entry_id: str, request: ActaRequest):
    """Queues the minutes of an existing transcription (button "Crear acta" of the web interface)."""
    with store_lock:
        entry = load_entry(entry_id)
        if entry["estado"] != "lista":
            raise HTTPException(409, "La transcripción aún no está lista")
        if entry.get("acta_estado") in ("en_cola", "generando"):
            raise HTTPException(409, "El acta ya se está creando")
        if not plain_text(entry).strip():
            raise HTTPException(400, "No se detectó voz en este audio: no hay nada que resumir")
        if acta_tokens(plain_text(entry)) > ACTA_MAX_TOTAL:
            raise HTTPException(400, "La transcripción es demasiado larga para crear su acta (más de ~10 horas de conversación)")
        entry.update(acta_estado="en_cola", acta_error=None,
                     acta_peticion={"titulo": request.titulo.strip()[:200], "participantes": request.participantes.strip()[:500]})
        save_entry(entry)
    acta_jobs.put(entry_id)
    return summary(load_entry(entry_id))


# --- Questions about a transcription (chat with the local model) ---------------------------------------
# The model reads the transcription and answers from it: "¿quién dijo que llamaría al proveedor?".
# Short ones are sent whole, always with the same beginning, so Ollama keeps them read between questions and the
# next answers start at once. Long ones: only the fragments most related to the question (and the minutes' tasks).
CHAT_CTX = 8192                                                     # fixed: a different size reloads the model
CHAT_TEXT = int(os.environ.get("PREGUNTAS_TOKENS", "3000"))         # up to this, the transcription is sent whole
CHAT_PART = 1500                                                    # longer: tokens of fragments per question
CHAT_HISTORY = 6                                                    # previous messages remembered
CHAT_SYSTEM = """Respondes preguntas sobre la transcripción automática de una conversación (una llamada o una reunión).
Cada línea es «Quién [minutos:segundos]: lo que dice»; {quien}.
Reglas:
- Responde EN ESPAÑOL, breve y directo, usando SOLO lo que aparece en la transcripción. No inventes nombres, fechas ni datos.
- Si la respuesta no aparece en la transcripción, dilo claramente («No aparece en la transcripción»).
- Primero responde con tus palabras en una frase (quién, qué, cuándo). Después, la prueba: quién lo dijo, el momento
  entre corchetes y sus palabras exactas entre comillas. Distingue quién lo dice de quién lo hará. Ejemplo:
  Pregunta: ¿Quién revisa las facturas?
  Respuesta: Las revisa Marta, antes del jueves. Lo dijo Pedro [3:12]: «Marta, revisa tú las facturas antes del jueves».
- La transcripción puede tener errores de reconocimiento: si algo es dudoso, dilo.
- Escribe texto normal, sin tablas, títulos ni notas: solo la respuesta, sin explicar cómo has llegado a ella.{parcial}"""
CHAT_WHO = "quién es un nombre o «Persona N» (voz sin nombre)"
CHAT_NO_WHO = ("en esta transcripción NO se sabe quién habla (las líneas empiezan por el momento): "
               "si te preguntan quién dijo algo, explica que no se distinguen las voces")
CHAT_PARTIAL = """
- La conversación es larga: solo recibes los fragmentos más relacionados con la pregunta («…» marca lo que se ha saltado)
  {acta}. Si no basta para responder, dilo y sugiere preguntar con otras palabras."""
STOPWORDS = set("""a al algo alguien ante asi aun con como cual cuales cuando cuanto de del desde donde dijo dice dicen
dijeron e el ella ellos en entre era es esa ese eso esta este esto fue ha han hay hizo la las le les lo los mas me mi
muy nada ni no nos o para pero por porque que quien quienes se sea segun ser si sin sobre su sus tambien te tiene un
una uno unos y ya yo hablo hablaron menciono comento hablaste habia algun alguna cosa cosas llamada reunion""".split())


def clock(seconds):
    seconds = int(seconds)
    h, m, s = seconds // 3600, seconds // 60 % 60, seconds % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def chat_lines(entry):
    """«Ana [1:05]: texto»: the same shape as the quotes the model has to give, so it copies who and when well."""
    out, call = [], entry.get("origen") == "llamada"
    for s in entry.get("segmentos", []):
        if not s["texto"]:
            continue
        who, text = s.get("hablante"), s["texto"]
        if not who and call and ": " in text[:62]:   # call lines are "Name: text"
            who, text = text.split(": ", 1)
        out.append(f"{who} [{clock(s['inicio'])}]: {text}" if who else f"[{clock(s['inicio'])}] {text}")
    return out


def stems(text):
    """Word roots to compare without accents or endings: "encargaba" and "encargo" -> "encar"."""
    return {w[:5] for w in re.findall(r"\w+", fold(text)) if len(w) > 2 and w not in STOPWORDS and not w.isdigit()}


def chat_context(entry, question, history):
    """(transcription to send, whether it is only part of it)."""
    lines = chat_lines(entry)
    if sum(len(l) // 3 + 1 for l in lines) <= CHAT_TEXT:
        return "\n".join(lines), False
    keys = stems(question)
    if len(keys) < 2:  # "¿y él qué dijo?": the previous question says what it is about
        keys |= stems(" ".join(m.texto for m in history if m.rol == "usuario")[-500:])
    line_stems = [stems(l) for l in lines]
    df = {k: sum(1 for ls in line_stems if k in ls) for k in keys}
    scores = [sum(1 / df[k] ** 0.5 for k in keys if k in ls) for ls in line_stems]   # rare words count more
    chosen, size = set(), 0
    for i in sorted(range(len(lines)), key=lambda i: -scores[i]):
        if scores[i] <= 0:
            break
        window = [j for j in range(max(0, i - 2), min(len(lines), i + 3)) if j not in chosen]  # with what is said around
        cost = sum(len(lines[j]) // 3 + 1 for j in window)
        if size + cost > CHAT_PART:
            if size:
                break
            window = [i]
            cost = len(lines[i]) // 3 + 1
        chosen.update(window)
        size += cost
    if not chosen:  # no word of the question appears: the beginning, which usually says what it is about
        for j, l in enumerate(lines):
            size += len(l) // 3 + 1
            if size > CHAT_PART:
                break
            chosen.add(j)
    out, prev = [], -1
    for j in sorted(chosen):
        if j != prev + 1:
            out.append("…")
        out.append(lines[j])
        prev = j
    if prev != len(lines) - 1:
        out.append("…")
    return "\n".join(out), True


def acta_brief(entry):
    """Summary, decisions and tasks of the minutes, if there are any: they help with long conversations."""
    acta = saved_acta(entry)
    if not acta:
        return ""
    out = [f"Resumen: {acta.get('resumen_ejecutivo', '')}"]
    out += [f"Decisión: {d}" for d in acta.get("decisiones", [])]
    out += [f"Tarea: {t.get('tarea')} — responsable: {t.get('responsable')} — plazo: {t.get('fecha_limite')}" for t in acta.get("tareas", [])]
    return "\n".join(out)[:3000]


class ChatMessage(BaseModel):
    rol: Literal["usuario", "ia"]
    texto: str = Field(max_length=4000)


class Question(BaseModel):
    pregunta: str = Field(min_length=1, max_length=1000)
    historial: List[ChatMessage] = Field(default_factory=list, max_length=40)


@app.post("/api/transcripciones/{entry_id}/preguntar")
def ask(entry_id: str, question: Question):
    """Answers a question about the transcription, written as it comes out (one JSON per line):
    {"t":"estado","texto"} while waiting · {"t":"texto","d"} pieces of the answer · {"t":"fin",...} · {"t":"error","texto"}."""
    entry = load_entry(entry_id)
    if entry["estado"] != "lista":
        raise HTTPException(409, "La transcripción aún no está lista")
    if not plain_text(entry).strip():
        raise HTTPException(400, "No se detectó voz en este audio: no hay nada que preguntar")
    history = question.historial[-CHAT_HISTORY:]
    text, partial = chat_context(entry, question.pregunta, history)
    brief = acta_brief(entry) if partial else ""
    who = any(s.get("hablante") for s in entry["segmentos"]) or entry.get("origen") == "llamada"
    system = CHAT_SYSTEM.format(
        quien=CHAT_WHO if who else CHAT_NO_WHO,
        parcial=CHAT_PARTIAL.format(acta="y, al final, lo esencial del acta de la reunión" if brief else "") if partial else "")
    system += f"\n\n<transcripcion>\n{text}\n</transcripcion>"
    if brief:
        system += f"\n\n<acta>\n{brief}\n</acta>"
    messages = [{"role": "system", "content": system}]
    messages += [{"role": "user" if m.rol == "usuario" else "assistant", "content": m.texto[:1500]} for m in history]
    messages.append({"role": "user", "content": question.pregunta.strip()})
    body = {"model": ACTA_MODEL, "stream": True, "messages": messages, "keep_alive": "30m",
            "options": {"temperature": 0.2, "top_p": 0.8, "top_k": 20, "repeat_penalty": 1.1, "num_predict": 700, "num_ctx": CHAT_CTX}}

    def line(**data):
        return json.dumps(data, ensure_ascii=False) + "\n"

    def answer():
        started = time.time()
        if not ia_lock.acquire(blocking=False):
            yield line(t="estado", texto="La IA está terminando de redactar un acta: tu pregunta empieza en cuanto acabe"
                       if ia_task["que"] == "acta" else "La IA está respondiendo otra pregunta: la tuya va justo después")
            while not ia_lock.acquire(timeout=2):
                yield line(t="espera")   # keeps the connection alive; a closed page stops here
        try:
            ia_task["que"] = "pregunta"
            yield line(t="estado", texto="Leyendo la transcripción…", parcial=partial)
            req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=1800) as res:
                    for raw in res:
                        part = json.loads(raw)
                        if part.get("message", {}).get("content"):
                            yield line(t="texto", d=part["message"]["content"])
                        if part.get("done"):
                            print(f"pregunta {entry_id}: {part.get('prompt_eval_count')} tokens leídos en "
                                  f"{part.get('prompt_eval_duration', 0) / 1e9:.0f} s, {part.get('eval_count')} escritos en "
                                  f"{part.get('eval_duration', 0) / 1e9:.0f} s", flush=True)
                            yield line(t="fin", segundos=round(time.time() - started), parcial=partial)
            except urllib.error.URLError as exc:
                print(f"pregunta {entry_id}: {getattr(exc, 'reason', exc)}", flush=True)
                yield line(t="error", texto="No se pudo conectar con la IA (Ollama). Comprueba que el transcriptor está arrancado con 2-INICIAR.bat."
                           if not isinstance(exc, urllib.error.HTTPError) else "La IA ha dado un error. Prueba otra vez.")
        finally:
            ia_task["que"] = None
            ia_lock.release()

    return StreamingResponse(answer(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.get("/api/transcripciones/{entry_id}/acta")
def get_acta(entry_id: str):
    load_entry(entry_id)
    return load_acta(entry_id)


def acta_date(acta):
    return datetime.fromisoformat(acta["creado"].replace("Z", "+00:00")).strftime("%d/%m/%Y")


def build_acta_md(entry, acta):
    def items(values, empty):
        return [f"- {v}" for v in values] or [f"- {empty}"]

    lines = [f"# Acta: {acta['titulo']}", "",
             f"**Fecha:** {acta_date(acta)}  ", f"**Audio:** {entry['archivo_original']}  ",
             f"**Participantes:** {', '.join(acta['participantes']) or 'No identificados'}", "",
             "## Resumen ejecutivo", "", acta["resumen_ejecutivo"], "", "## Temas tratados", ""]
    for i, b in enumerate(acta["bloques"], 1):
        lines += [f"### {i}. {b['tema']}", "", b["resumen"], ""]
    lines += ["## Puntos clave", "", *items(acta["puntos_clave"], "Ninguno"), "",
              "## Decisiones", "", *items(acta["decisiones"], "No se tomaron decisiones explícitas"), "",
              "## Tareas pendientes", ""]
    if acta["tareas"]:
        cell = lambda s: s.replace("|", "/").replace("\n", " ")
        lines += ["| Tarea | Responsable | Fecha límite |", "|---|---|---|"]
        lines += [f"| {cell(t['tarea'])} | {cell(t['responsable'])} | {cell(t['fecha_limite'])} |" for t in acta["tareas"]]
    else:
        lines.append("- No hay tareas pendientes")
    lines += ["", "---", "", "## Transcripción completa", "", plain_text(entry), "", "",
              "*Acta generada automáticamente con Whisper + Ollama. Revísala antes de distribuirla.*", ""]
    return "\n".join(lines)


def build_acta_docx(entry, acta):
    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(11)
    doc.add_heading(f"Acta: {acta['titulo']}", level=1)
    for label, value in (("Fecha", acta_date(acta)), ("Audio", entry["archivo_original"]),
                         ("Participantes", ", ".join(acta["participantes"]) or "No identificados")):
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(0)
        p.add_run(f"{label}: ").bold = True
        p.add_run(value)

    doc.add_heading("Resumen ejecutivo", level=2)
    doc.add_paragraph(acta["resumen_ejecutivo"])
    doc.add_heading("Temas tratados", level=2)
    for i, b in enumerate(acta["bloques"], 1):
        doc.add_heading(f"{i}. {b['tema']}", level=3)
        doc.add_paragraph(b["resumen"])
    for title, values, empty in (("Puntos clave", acta["puntos_clave"], "Ninguno"),
                                 ("Decisiones", acta["decisiones"], "No se tomaron decisiones explícitas")):
        doc.add_heading(title, level=2)
        for v in values or [empty]:
            doc.add_paragraph(v, style="List Bullet")

    doc.add_heading("Tareas pendientes", level=2)
    if acta["tareas"]:
        table = doc.add_table(rows=1, cols=3)
        table.style = "Table Grid"
        for cell, text in zip(table.rows[0].cells, ("Tarea", "Responsable", "Fecha límite")):
            cell.paragraphs[0].add_run(text).bold = True
        for t in acta["tareas"]:
            for cell, text in zip(table.add_row().cells, (t["tarea"], t["responsable"], t["fecha_limite"])):
                cell.text = text
    else:
        doc.add_paragraph("No hay tareas pendientes")

    doc.add_page_break()
    doc.add_heading("Transcripción completa", level=2)
    for seg in entry["segmentos"]:
        if seg["texto"]:
            p = doc.add_paragraph()
            mark = p.add_run(f"[{short_time(seg['inicio'])}]  ")
            mark.font.size, mark.font.color.rgb = Pt(9), RGBColor(0x6B, 0x72, 0x80)
            p.add_run(seg["texto"])
    note = doc.add_paragraph().add_run("Acta generada automáticamente con Whisper + Ollama. Revísala antes de distribuirla.")
    note.italic, note.font.size, note.font.color.rgb = True, Pt(9), RGBColor(0x6B, 0x72, 0x80)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


@app.get("/api/transcripciones/{entry_id}/acta/exportar")
def export_acta(entry_id: str, formato: Literal["md", "docx"] = Query("docx")):
    entry = load_entry(entry_id)
    acta = load_acta(entry_id)
    if formato == "md":
        body, media = build_acta_md(entry, acta).encode("utf-8"), "text/markdown; charset=utf-8"
    else:
        body = build_acta_docx(entry, acta)
        media = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    return download(body, media, f"Acta - {entry['nombre']}.{formato}")


# --- Sending the minutes to Notion and by email (n8n workflows) --------------
# The Notion secret and the email password live only in the n8n credentials. Here we keep the
# Notion page chosen by each user (+ the "Actas" database n8n creates in it) and their last email addresses.

notion_lock = threading.Lock()


class NotionPerson(BaseModel):
    id: str = Field(pattern=r"^[0-9a-fA-F-]{32,36}$")
    nombre: str = Field(max_length=200)


class NotionRequest(BaseModel):
    pagina: str = ""
    avisar: List[NotionPerson] = Field(default=[], max_length=30)  # mentioned in the page → Notion notifies them


def config_path(user, name):
    """notion.json / correo.json of each user. The administrator keeps the files from before the accounts."""
    return os.path.join(HISTORY_DIR, name) if user["rol"] == "admin" else os.path.join(auth.ACCOUNTS_DIR, f"{user['id']}-{name}")


def read_config(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def notion_page_id(link):
    """Page id from a Notion link (…/Actas-Reuniones-1a2b3c4d…?source=copy_link) or from the bare id."""
    path = link.strip().split("?")[0].split("#")[0].lower().replace("-", "")
    m = re.search(r"([0-9a-f]{32})$", path)
    if not m:
        return None
    h = m.group(1)
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


N8N_FLOWS = {  # webhook → (name of the workflow, credential it needs)
    "acta-notion": ("Enviar acta a Notion", "«Notion API»"),
    "notion-usuarios": ("Enviar acta a Notion", "«Notion API»"),
    "acta-correo": ("Enviar acta por correo", "de correo «SMTP»"),
}


def call_n8n(webhook, payload):
    flow, credential = N8N_FLOWS[webhook]
    req = urllib.request.Request(f"{N8N_URL}/webhook/{webhook}", data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise HTTPException(502, f"El flujo «{flow}» no está activo en n8n. Ejecuta 1-INSTALAR.bat otra vez.")
        raise HTTPException(502, f"El flujo «{flow}» de n8n ha fallado. Lo normal es que n8n aún no tenga la credencial "
                                 f"{credential}: créala en http://localhost:5678 y vuelve a ejecutar 1-INSTALAR.bat "
                                 "(ver «LEEME PRIMERO.txt»).")
    except (urllib.error.URLError, TimeoutError):
        raise HTTPException(502, "No se pudo conectar con n8n. Comprueba que el transcriptor está iniciado (2-INICIAR.bat).")


@app.get("/api/notion")
def notion_status(request: Request):
    config = read_config(config_path(request.state.user, "notion.json"))
    return {"configurado": bool(config.get("pagina_id")), "avisar": config.get("avisar", [])}


@app.get("/api/notion/usuarios")
def notion_users():
    """Members of the Notion workspace, to choose whom to notify (mention) when sending the minutes."""
    result = call_n8n("notion-usuarios", {})
    if not result.get("ok"):
        raise HTTPException(502, result.get("error") or "No se pudo leer la lista de miembros de Notion")
    return {"personas": result["personas"]}


@app.post("/api/transcripciones/{entry_id}/acta/notion")
def send_to_notion(entry_id: str, request: Request, body: NotionRequest):
    """Button "Enviar a Notion": n8n creates a page with the minutes and we keep its link in acta.json."""
    entry = load_entry(entry_id)
    acta = load_acta(entry_id)
    with notion_lock:  # one at a time, so the "Actas" database is never created twice
        path = config_path(request.state.user, "notion.json")
        config = read_config(path)
        if body.pagina.strip():
            page = notion_page_id(body.pagina)
            if not page:
                raise HTTPException(400, "Ese enlace no es de una página de Notion. En Notion: Compartir → Copiar enlace.")
            if page != config.get("pagina_id"):
                config = {"pagina_id": page}
        if not config.get("pagina_id"):
            raise HTTPException(400, "Falta el enlace de la página de Notion donde guardar las actas")

        payload = {"pagina_id": config["pagina_id"], "database_id": config.get("database_id", ""),
                   "fecha": entry["creado"], "audio": entry["archivo_original"],
                   "transcripcion": plain_text(entry), "acta": Acta.model_validate(acta).model_dump(),
                   "avisar": [p.model_dump() for p in body.avisar]}
        result = call_n8n("acta-notion", payload)
        if not result.get("ok") and result.get("codigo") == "object_not_found" and payload["database_id"]:
            payload["database_id"] = ""  # the "Actas" database was deleted in Notion: create it again
            result = call_n8n("acta-notion", payload)
        if not result.get("ok"):
            raise HTTPException(502, result.get("error") or "Notion no ha creado la página")
        config["database_id"] = result["database_id"]
        config["avisar"] = [p.id for p in body.avisar]  # same people ticked next time
        write_json(path, config)

    avisados = [p.nombre for p in body.avisar]
    with store_lock:
        acta = load_acta(entry_id)
        acta.update(notion_url=result["url"], notion_enviado=now_iso(), notion_avisados=avisados)
        write_json(os.path.join(entry_dir(entry_id), "acta.json"), acta)
    return {"url": result["url"], "avisados": avisados}


class MailRequest(BaseModel):
    de: str
    para: str
    fecha: str = ""


def email_list(text, field):
    emails = [e for e in re.split(r"[\s,;]+", text.strip()) if e]
    bad = [e for e in emails if not EMAIL_PATTERN.match(e)]
    if bad:
        raise HTTPException(400, f"Revisa {field}: «{bad[0]}» no es una dirección de correo")
    if not emails:
        raise HTTPException(400, f"Falta {field}")
    return emails


@app.get("/api/correo")
def mail_defaults(request: Request):
    """Addresses used last time, to fill in the form."""
    config = read_config(config_path(request.state.user, "correo.json"))
    return {"de": config.get("de", ""), "para": config.get("para", "")}


@app.post("/api/transcripciones/{entry_id}/acta/correo")
def send_by_email(entry_id: str, request: Request, body: MailRequest):
    """Button "Enviar por correo": n8n emails the minutes (summary in the body, Word attached)."""
    entry = load_entry(entry_id)
    acta = load_acta(entry_id)
    sender = email_list(body.de, "tu correo")
    if len(sender) > 1:
        raise HTTPException(400, "Escribe solo un correo como remitente")
    to = email_list(body.para, "a quién se envía")
    if len(to) > 30:
        raise HTTPException(400, "Como máximo 30 destinatarios")

    payload = {"de": sender[0], "para": ", ".join(to), "fecha": body.fecha[:60],
               "notion_url": acta.get("notion_url", ""), "acta": Acta.model_validate(acta).model_dump(),
               "archivo": f"Acta - {entry['nombre']}.docx",
               "word": base64.b64encode(build_acta_docx(entry, acta)).decode("ascii")}
    result = call_n8n("acta-correo", payload)
    if not result.get("ok"):
        raise HTTPException(502, result.get("error") or "No se pudo enviar el correo")

    write_json(config_path(request.state.user, "correo.json"), {"de": sender[0], "para": ", ".join(to)})
    with store_lock:
        acta = load_acta(entry_id)
        acta.update(correo_enviado=now_iso(), correo_para=to)
        write_json(os.path.join(entry_dir(entry_id), "acta.json"), acta)
    return {"para": to}


# --- Web interface ----------------------------------------------------------

@app.get("/", include_in_schema=False)
def index(request: Request):
    page = "index.html" if auth.current_user(request) else "entrar.html"
    # ?v=<modification time> so browsers never keep an old app.js / styles.css after an update
    with open(os.path.join(STATIC_DIR, page), encoding="utf-8") as f:
        html = f.read()
    for name in ("app.js", "chat.js", "voz.js", "llamadas.js", "grabar.js", "avisos.js", "entrar.js", "styles.css"):
        version = int(os.path.getmtime(os.path.join(STATIC_DIR, name)))
        html = html.replace(f"/static/{name}", f"/static/{name}?v={version}")
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})


# Installable app (PWA): the manifest, and the service worker, which must be served from the root to cover the whole app
@app.get("/manifest.webmanifest", include_in_schema=False)
def manifest():
    return FileResponse(os.path.join(STATIC_DIR, "manifest.webmanifest"), media_type="application/manifest+json")


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    return FileResponse(os.path.join(STATIC_DIR, "sw.js"), media_type="text/javascript", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
