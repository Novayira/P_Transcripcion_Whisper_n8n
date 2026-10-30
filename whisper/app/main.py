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
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import List, Literal, Optional
from urllib.parse import quote

import whisper
from docx import Document
from docx.shared import Pt, RGBColor
from fastapi import Body, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

MODEL_NAME = "base"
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
NOTION_CONFIG = os.path.join(HISTORY_DIR, "notion.json")
MAIL_CONFIG = os.path.join(HISTORY_DIR, "correo.json")
EMAIL_PATTERN = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")

# This service runs as root but n8n (user "node") must be able to overwrite the same .txt files
os.umask(0)

model = whisper.load_model(MODEL_NAME)

# Whisper reports progress through tqdm: replace it to know how far the current job is
progress = {"id": None, "done": 0, "total": 0, "started": None}


class _ProgressBar:
    def __init__(self, total=0, **kwargs):
        progress["done"], progress["total"] = 0, total or 0

    def update(self, n=1):
        progress["done"] += n

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


# "whisper.transcribe" is also the name of a function, so take the module from sys.modules
sys.modules["whisper.transcribe"].tqdm = types.SimpleNamespace(tqdm=_ProgressBar)

jobs: "queue.Queue[str]" = queue.Queue()
job_options = {}   # id -> {"word": bool, "done": threading.Event, "words": list}; only for /transcribe callers
store_lock = threading.Lock()
# Minutes requested from the web interface: their own queue, one at a time (Ollama uses all CPU cores)
acta_jobs: "queue.Queue[str]" = queue.Queue()
acta_progress = {"id": None, "started": None, "estimado": None}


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
    try:
        with open(os.path.join(entry_dir(entry_id), "datos.json"), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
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
    elif entry["estado"] == "en_cola":
        pending = list(jobs.queue)
        data["posicion_cola"] = pending.index(entry["id"]) + 1 if entry["id"] in pending else None
    if entry.get("acta_estado") == "generando" and acta_progress["id"] == entry["id"]:
        data["acta_segundos"] = round(time.time() - acta_progress["started"], 1)
        data["acta_estimado"] = acta_progress["estimado"]
    elif entry.get("acta_estado") == "en_cola":
        pending = list(acta_jobs.queue)
        data["acta_posicion"] = pending.index(entry["id"]) + 1 if entry["id"] in pending else None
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


def plain_text(entry):
    return "\n".join(s["texto"] for s in entry.get("segmentos", []) if s["texto"])


def write_txt(entry):
    os.makedirs(TXT_DIR, exist_ok=True)
    with open(os.path.join(TXT_DIR, entry["archivo_txt"]), "w", encoding="utf-8") as f:
        f.write(plain_text(entry) + "\n")


def create_entry(upload: UploadFile, language: str, origin: str, opts: Optional[dict] = None):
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
            "idioma_solicitado": language,
            "idioma": None,
            "modelo": MODEL_NAME,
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
        audio = whisper.load_audio(os.path.join(entry_dir(entry_id), entry["archivo_audio"]))
        entry["duracion"] = round(len(audio) / SAMPLE_RATE, 1)
        save_entry(entry)
        lang = entry["idioma_solicitado"]
        result = model.transcribe(
            audio,
            language=None if lang == "auto" else lang,
            word_timestamps=opts["word"],
            verbose=False,
        )
        entry["idioma"] = result["language"]
        entry["segmentos"] = [
            {"inicio": round(s["start"], 2), "fin": round(s["end"], 2), "texto": s["text"].strip()}
            for s in result["segments"]
        ]
        entry["texto"] = plain_text(entry)
        if opts["word"]:
            opts["words"] = [
                {"word": w["word"], "start": w["start"], "end": w["end"]}
                for s in result["segments"] for w in s.get("words", [])
            ]
        entry["estado"] = "lista"
        if entry["origen"] == "web":
            write_txt(entry)
    except Exception as exc:  # keep the worker alive whatever happens
        entry["estado"] = "error"
        if "Failed to load audio" in str(exc):
            entry["error"] = "No se pudo leer el archivo. ¿Es un audio o vídeo válido?"
        else:
            entry["error"] = str(exc)[:500]
    finally:
        progress.update(id=None, done=0, total=0, started=None)
    entry["terminado"] = now_iso()
    entry["segundos_proceso"] = round(time.time() - started, 1)
    if os.path.isdir(entry_dir(entry_id)):
        save_entry(entry)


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
    yield


app = FastAPI(title="Transcriptor Whisper", lifespan=lifespan)


# --- API for n8n (response format unchanged) --------------------------------

@app.post("/transcribe")
def transcribe(
    file: UploadFile = File(...),
    transcriptType: Literal["segment", "word"] = Query("segment"),
    returnTimestamps: bool = Query(False),
    # Language code (e.g. "es", "en"); "auto" lets Whisper detect it from the first 30 s
    language: str = Query("es"),
    # Shown in the history: "formulario", "carpeta"...
    origen: str = Query("api"),
):
    opts = {"word": transcriptType == "word", "done": threading.Event(), "words": None}
    entry = create_entry(file, language.lower(), origen[:20], opts)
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
    done = [e for e in all_entries() if e["estado"] == "lista" and e.get("duracion") and e.get("segundos_proceso")]
    ratio = sum(e["segundos_proceso"] for e in done) / sum(e["duracion"] for e in done) if done else 0.25
    return {"modelo": MODEL_NAME, "en_cola": jobs.qsize(), "procesando": progress["id"], "ratio": round(ratio, 3)}


@app.get("/api/transcripciones")
def list_entries():
    return [summary(e) for e in all_entries()]


@app.post("/api/transcripciones")
def upload(file: UploadFile = File(...), idioma: str = Form("es")):
    return summary(create_entry(file, idioma.lower(), "web"))


@app.get("/api/transcripciones/{entry_id}")
def get_entry(entry_id: str):
    entry = load_entry(entry_id)
    data = summary(entry)
    data["segmentos"] = entry["segmentos"]
    return data


class EntryUpdate(BaseModel):
    nombre: Optional[str] = None
    segmentos: Optional[List[str]] = None


@app.put("/api/transcripciones/{entry_id}")
def update_entry(entry_id: str, changes: EntryUpdate):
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
        entry["modificado"] = now_iso()
        save_entry(entry)
    return get_entry(entry_id)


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
    return FileResponse(os.path.join(entry_dir(entry_id), entry["archivo_audio"]))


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
            f"{i}\n{srt_time(s['inicio'])} --> {srt_time(s['fin'])}\n{s['texto']}\n"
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
La transcripción puede tener errores de reconocimiento de voz y no indica quién habla.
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
ACTA_MAX_CTX = 32768


def acta_tokens(text):
    """Rough size of the request (≈ 3 characters per token + instructions + answer)."""
    return len(text) // 3 + 4000


def generate_acta(entry_id):
    entry = load_entry(entry_id)
    request = entry.get("acta_peticion") or {}
    text = plain_text(entry)
    tokens = acta_tokens(text)
    user = ""
    if request.get("titulo"):
        user += f"Título indicado por el usuario: {request['titulo']}\n"
    if request.get("participantes"):
        user += f"Participantes indicados por el usuario: {request['participantes']}\n"
    user += f"\n<transcripcion>\n{text}\n</transcripcion>"
    body = {
        "model": ACTA_MODEL,
        "stream": False,
        "format": ACTA_SCHEMA,
        # Qwen's recommended sampling + anti-repetition; num_predict is a last safety stop
        "options": {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "repeat_penalty": 1.1, "num_predict": 3000,
                    "num_ctx": max(4096, -(-tokens // 2048) * 2048)},
        "messages": [{"role": "system", "content": ACTA_SYSTEM}, {"role": "user", "content": user}],
    }
    req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", json.dumps(body).encode("utf-8"),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=3600) as res:
        answer = json.load(res)
    data = json.loads(answer["message"]["content"])
    data["segundos_ia"] = round(answer.get("total_duration", 0) / 1e9)
    store_acta(entry_id, data)


def acta_worker():
    while True:
        entry_id = acta_jobs.get()
        try:
            entry = load_entry(entry_id)
        except HTTPException:
            continue  # deleted while waiting
        # Measured on a mid-range laptop CPU: reads ~15 tokens/s (transcription + ~650 of instructions),
        # writes a ~750-token answer at ~4 tokens/s
        acta_progress.update(id=entry_id, started=time.time(),
                             estimado=round((len(plain_text(entry)) / 3 + 650) / 15 + 190))
        try:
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
            acta_progress.update(id=None, started=None, estimado=None)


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
        if acta_tokens(plain_text(entry)) > ACTA_MAX_CTX:
            raise HTTPException(400, "La transcripción es demasiado larga para resumirla de una vez (más de ~1 h 15 min de conversación)")
        entry.update(acta_estado="en_cola", acta_error=None,
                     acta_peticion={"titulo": request.titulo.strip()[:200], "participantes": request.participantes.strip()[:500]})
        save_entry(entry)
    acta_jobs.put(entry_id)
    return summary(load_entry(entry_id))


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
# Notion page chosen by the user (+ the "Actas" database n8n creates in it) and the last email addresses.

notion_lock = threading.Lock()


class NotionPerson(BaseModel):
    id: str = Field(pattern=r"^[0-9a-fA-F-]{32,36}$")
    nombre: str = Field(max_length=200)


class NotionRequest(BaseModel):
    pagina: str = ""
    avisar: List[NotionPerson] = Field(default=[], max_length=30)  # mentioned in the page → Notion notifies them


def read_config(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def notion_config():
    return read_config(NOTION_CONFIG)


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
def notion_status():
    config = notion_config()
    return {"configurado": bool(config.get("pagina_id")), "avisar": config.get("avisar", [])}


@app.get("/api/notion/usuarios")
def notion_users():
    """Members of the Notion workspace, to choose whom to notify (mention) when sending the minutes."""
    result = call_n8n("notion-usuarios", {})
    if not result.get("ok"):
        raise HTTPException(502, result.get("error") or "No se pudo leer la lista de miembros de Notion")
    return {"personas": result["personas"]}


@app.post("/api/transcripciones/{entry_id}/acta/notion")
def send_to_notion(entry_id: str, request: NotionRequest):
    """Button "Enviar a Notion": n8n creates a page with the minutes and we keep its link in acta.json."""
    entry = load_entry(entry_id)
    acta = load_acta(entry_id)
    with notion_lock:  # one at a time, so the "Actas" database is never created twice
        config = notion_config()
        if request.pagina.strip():
            page = notion_page_id(request.pagina)
            if not page:
                raise HTTPException(400, "Ese enlace no es de una página de Notion. En Notion: Compartir → Copiar enlace.")
            if page != config.get("pagina_id"):
                config = {"pagina_id": page}
        if not config.get("pagina_id"):
            raise HTTPException(400, "Falta el enlace de la página de Notion donde guardar las actas")

        payload = {"pagina_id": config["pagina_id"], "database_id": config.get("database_id", ""),
                   "fecha": entry["creado"], "audio": entry["archivo_original"],
                   "transcripcion": plain_text(entry), "acta": Acta.model_validate(acta).model_dump(),
                   "avisar": [p.model_dump() for p in request.avisar]}
        result = call_n8n("acta-notion", payload)
        if not result.get("ok") and result.get("codigo") == "object_not_found" and payload["database_id"]:
            payload["database_id"] = ""  # the "Actas" database was deleted in Notion: create it again
            result = call_n8n("acta-notion", payload)
        if not result.get("ok"):
            raise HTTPException(502, result.get("error") or "Notion no ha creado la página")
        config["database_id"] = result["database_id"]
        config["avisar"] = [p.id for p in request.avisar]  # same people ticked next time
        write_json(NOTION_CONFIG, config)

    avisados = [p.nombre for p in request.avisar]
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
def mail_defaults():
    """Addresses used last time, to fill in the form."""
    config = read_config(MAIL_CONFIG)
    return {"de": config.get("de", ""), "para": config.get("para", "")}


@app.post("/api/transcripciones/{entry_id}/acta/correo")
def send_by_email(entry_id: str, request: MailRequest):
    """Button "Enviar por correo": n8n emails the minutes (summary in the body, Word attached)."""
    entry = load_entry(entry_id)
    acta = load_acta(entry_id)
    sender = email_list(request.de, "tu correo")
    if len(sender) > 1:
        raise HTTPException(400, "Escribe solo un correo como remitente")
    to = email_list(request.para, "a quién se envía")
    if len(to) > 30:
        raise HTTPException(400, "Como máximo 30 destinatarios")

    payload = {"de": sender[0], "para": ", ".join(to), "fecha": request.fecha[:60],
               "notion_url": acta.get("notion_url", ""), "acta": Acta.model_validate(acta).model_dump(),
               "archivo": f"Acta - {entry['nombre']}.docx",
               "word": base64.b64encode(build_acta_docx(entry, acta)).decode("ascii")}
    result = call_n8n("acta-correo", payload)
    if not result.get("ok"):
        raise HTTPException(502, result.get("error") or "No se pudo enviar el correo")

    write_json(MAIL_CONFIG, {"de": sender[0], "para": ", ".join(to)})
    with store_lock:
        acta = load_acta(entry_id)
        acta.update(correo_enviado=now_iso(), correo_para=to)
        write_json(os.path.join(entry_dir(entry_id), "acta.json"), acta)
    return {"para": to}


# --- Web interface ----------------------------------------------------------

@app.get("/", include_in_schema=False)
def index():
    # ?v=<modification time> so browsers never keep an old app.js / styles.css after an update
    with open(os.path.join(STATIC_DIR, "index.html"), encoding="utf-8") as f:
        html = f.read()
    for name in ("app.js", "styles.css"):
        version = int(os.path.getmtime(os.path.join(STATIC_DIR, name)))
        html = html.replace(f"/static/{name}", f"/static/{name}?v={version}")
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
