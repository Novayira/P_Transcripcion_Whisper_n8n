# In whisper/app/directo.py
# Recording a meeting in the browser ("Transcribir" > "Grabar una reunión") with the text shown while people speak.
# Same as the live transcription of calls (llamadas.py): the browser cuts the microphone into phrases (16 kHz, 16-bit
# mono PCM, binary frames) and this service transcribes them, one at a time and before the audio files.
# That text is only a preview: when the recording ends, the browser uploads the whole recording, which is
# transcribed as any other audio (more accurate, with the whole context, and with the voices told apart if asked).
import asyncio
import json
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool

import auth
import llamadas

router = APIRouter(prefix="/api/directo")
MAX_WAITING = 6          # phrases of one recording waiting for Whisper; beyond that they are dropped


@router.websocket("/ws")
async def socket(ws: WebSocket):
    user = auth.current_user(ws)
    if not user or not llamadas.same_origin(ws):
        await ws.close(code=4401)
        return
    await ws.accept()
    session = {"language": "es", "started": time.time(), "waiting": 0, "previous": ""}

    async def phrase(data, said, seconds):
        try:
            async with llamadas.voice_lock:
                text = await run_in_threadpool(llamadas.transcriber, data, session["language"], session["previous"], user["id"])
        except Exception as exc:
            print(f"directo: {exc}", flush=True)
            return
        finally:
            session["waiting"] -= 1
            llamadas.pending -= 1
        if text:
            session["previous"] = text
            await llamadas.send(ws, {"t": "texto", "linea": {"t": round(said, 1), "d": round(seconds, 1), "texto": text}})

    try:
        while True:
            frame = await ws.receive()
            if frame["type"] == "websocket.disconnect":
                break
            data = frame.get("bytes")
            if data is not None:
                if llamadas.transcriber is None or not 3200 <= len(data) <= llamadas.MAX_PHRASE or len(data) % 2:
                    continue
                if session["waiting"] >= MAX_WAITING:
                    await llamadas.send(ws, {"t": "lenta"})
                    continue
                seconds = len(data) / 2 / llamadas.VOICE_RATE
                session["waiting"] += 1
                llamadas.pending += 1
                asyncio.create_task(phrase(data, max(0.0, time.time() - seconds - session["started"]), seconds))
                continue
            try:
                message = json.loads(frame.get("text") or "")
            except ValueError:
                continue
            if isinstance(message, dict) and message.get("t") == "idioma":
                language = str(message.get("idioma", "es"))[:5]
                if language.isalpha():
                    session["language"] = language
    except WebSocketDisconnect:
        pass
