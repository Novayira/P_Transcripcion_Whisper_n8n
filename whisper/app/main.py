# In whisper/app/main.py
# Whisper transcription service: web interface, history, queue and the /transcribe API used by n8n.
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
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import List, Literal, Optional
from urllib.parse import quote

import whisper
from docx import Document
from docx.shared import Pt, RGBColor
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

MODEL_NAME = "base"
SAMPLE_RATE = 16000
HISTORY_DIR = "/shared/historial"
TXT_DIR = "/shared/transcripciones"
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".oga", ".opus", ".flac", ".webm", ".mp4", ".aac", ".wma", ".mkv", ".mov"}
ID_PATTERN = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")
ACTIVE_STATES = ("en_cola", "procesando")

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
    threading.Thread(target=worker, daemon=True).start()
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
    filename = f"{entry['nombre']}.{formato}"
    ascii_name = filename.encode("ascii", "replace").decode().replace("?", "_").replace('"', "_")
    disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
    return Response(body, media_type=media, headers={"Content-Disposition": disposition})


# --- Web interface ----------------------------------------------------------

@app.get("/", include_in_schema=False)
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"), headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
