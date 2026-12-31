# Arquitectura

Cómo están conectadas las piezas, dónde se guarda cada cosa y por qué está configurado así.

## Vista general

```
                      Tu portátil (Windows)
 ┌───────────────────────────────────────────────────────────────────┐
 │  Navegador ── http://localhost:9000 (interfaz principal) ─┐       │
 │     │ http://localhost:5678/form/transcribir (sencillo)   │       │
 │     ▼                                                     │       │
 │  Docker Desktop (WSL2) — proyecto "transcriptor"                  │
 │  ┌─────────────────────────────────────────────────────────────┐  │
 │  │ red interna: video-kit-network                              │  │
 │  │                                                             │  │
 │  │  ┌──────────┐  guarda flujos,  ┌──────────────┐             │  │
 │  │  │ postgres │◄─ usuarios y ───┤     n8n      │◄── :5678    │  │
 │  │  │ (16)     │   ejecuciones    │   2.44.6     │             │  │
 │  │  └──────────┘                  └──┬────────┬──┘             │  │
 │  │           texto → acta (JSON)     │        │ POST multipart │  │
 │  │       http://ollama:11434/api/chat│        │ /transcribe    │  │
 │  │                                   ▼        ▼                │  │
 │  │                        ┌──────────────┐ ┌──────────────┐    │  │
 │  │             :11434 ───►│    ollama    │ │   whisper    │    │  │
 │  │                        │ qwen3:4b     │ │ FastAPI+base │    │  │
 │  │                        └──────────────┘ └──────────────┘    │  │
 │  │        /shared (n8n y whisper)                              │  │
 │  └────────────────┬────────────────────────────────────────────┘  │
 │                   │  carpeta montada                              │
 │  C:\Transcriptor\shared-data\  (audios\, transcripciones\, actas\)│
 └───────────────────────────────────────────────────────────────────┘
```

Los puertos `5678`, `9000` y `11434` se publican **solo en `127.0.0.1`**: nadie de la red local puede usarlos.

**Lo único que sale a Internet** (opcional, y solo al pulsar un botón en la vista del acta): la interfaz llama a un *webhook* de n8n y es **n8n** quien envía el acta a **Notion** (`api.notion.com`: página en la tabla «Actas», con @menciones para avisar a los compañeros) o **por correo** (servidor SMTP). Los secretos de Notion y del correo solo están en las credenciales de n8n, cifradas. Ver [WORKFLOWS.md](WORKFLOWS.md#4-enviar-acta-a-notion).

```
Interfaz (:9000) ─► whisper/main.py ─► n8n /webhook/acta-notion ─► api.notion.com
                                    ├► n8n /webhook/notion-usuarios ─► api.notion.com (lista de miembros)
                                    └► n8n /webhook/acta-correo ─► servidor SMTP
```

## Componentes

### Postgres (`postgres:16-alpine`)
Base de datos de n8n: guarda los flujos, la cuenta de usuario, las credenciales (cifradas con `N8N_ENCRYPTION_KEY`) y el historial de ejecuciones. No se publica ningún puerto. Tiene un *healthcheck* (`pg_isready`) y n8n espera a que esté sano antes de arrancar.

> n8n muestra el aviso `Postgres 16 is outside the supported range`. Es solo un aviso; funciona. En una instalación nueva se podría usar `postgres:17-alpine` (en una existente requiere migrar datos).

### n8n (`n8nio/n8n:2.44.6`)
Herramienta de automatización con editor visual. Aquí aloja los **formularios web** (transcribir y acta) y los **cinco flujos**: transcribir, transcribir una carpeta, acta de reunión, enviar a Notion y enviar por correo (ver [WORKFLOWS.md](WORKFLOWS.md)). Variables relevantes de `docker-compose.yml`:

| Variable | Valor | Para qué |
|---|---|---|
| `DB_TYPE` / `DB_POSTGRESDB_*` | `postgresdb`, host `postgres` | Usar Postgres en vez de SQLite |
| `N8N_ENCRYPTION_KEY` | de `.env` | Cifra credenciales guardadas. **No cambiarla** tras el primer arranque |
| `N8N_USER_MANAGEMENT_JWT_SECRET` | de `.env` | Firma las sesiones de usuario |
| `N8N_RESTRICT_FILE_ACCESS_TO` | `/shared` | Desde n8n 2.0 los nodos de archivos solo pueden tocar `~/.n8n-files`; esto les permite usar `/shared` (y nada más) |
| `N8N_DEFAULT_BINARY_DATA_MODE` | `filesystem` | Los audios subidos se guardan en disco en vez de en memoria (audios grandes) |
| `N8N_RUNNERS_ENABLED` | `true` | Ejecuta el código de los nodos en procesos aparte (usa el puerto interno 5679) |
| `N8N_DIAGNOSTICS_ENABLED`, `N8N_PERSONALIZATION_ENABLED` | `false` | No enviar telemetría |

La versión está **fijada** (no `latest`) porque los flujos se construyeron y probaron en la 2.44.6; versiones nuevas cambian a menudo los nodos.

### Whisper (imagen propia `transcriptor-whisper`, `whisper/Dockerfile`)
Modelo de voz a texto Whisper (de OpenAI), ejecutado con **faster-whisper**, envuelto en una aplicación FastAPI que ofrece:

- la **interfaz web** principal y su API (cola, historial, edición, exportación): ver [INTERFAZ.md](INTERFAZ.md);
- el endpoint `/transcribe` que usan los flujos de n8n.

| Capa | Versión | Nota |
|---|---|---|
| Imagen base | `python:3.10-slim` | Imagen final de unos 0,9 GB (con PyTorch y openai-whisper eran 4,9 GB) |
| faster-whisper | `1.2.1` | Los mismos modelos de Whisper sobre CTranslate2, con pesos de 8 bits (`int8`) en el procesador. Decodifica audio y vídeo con PyAV, que trae su propio FFmpeg. Incluye el filtro de silencios (Silero VAD) |
| FastAPI / Uvicorn | `0.159.1` / `0.54.0` | Servidor web de la API |
| python-docx | `1.1.2` | Exportación a Word |
| sherpa-onnx | `2.0.4` | **Distinguir quién habla**: segmentación *pyannote 3.0* + *embeddings* 3D-Speaker ERes2Net (~45 MB, descargados al crear la imagen en `/opt/voces`). Añade ~0,15 GB a la imagen |
| Modelo | `base` (~140 MB, `Systran/faster-whisper-base`) | Se descarga de Hugging Face al primer arranque y se guarda en el volumen `whisper_storage` (`/root/.cache/whisper/faster-whisper`); después funciona sin Internet |

### Ollama (`ollama/ollama:0.40.11`)
Ejecuta el modelo de lenguaje que redacta las **actas de reunión** (flujo `acta-reunion.json`, ver [WORKFLOWS.md](WORKFLOWS.md#3-acta-de-reunión-transcripción--resumen-con-ia)). El modelo `qwen3:4b-instruct` (2,5 GB, cuantizado Q4_K_M) lo descarga `1-INSTALAR.bat` con `ollama pull` y se guarda en el volumen `ollama_storage`.

| Variable | Valor | Para qué |
|---|---|---|
| `OLLAMA_KEEP_ALIVE` | `10m` | Mantiene el modelo en RAM 10 min tras un acta (la siguiente empieza antes) y después la libera |
| `OLLAMA_FLASH_ATTENTION` + `OLLAMA_KV_CACHE_TYPE` | `1` + `q8_0` | Guarda la "memoria de contexto" en 8 bits: la mitad de RAM con transcripciones largas |

Por qué este modelo: Qwen es uno de los propuestos en el planteamiento del proyecto, escribe bien en español y el de 4B es el mayor que cabe con holgura junto a Whisper en un portátil de 16 GB sin GPU. Ocupa unos 3,3–3,8 GB de RAM mientras trabaja. En un portátil de gama media sin GPU lee unos 13–22 *tokens*/s y escribe unos 4 *tokens*/s.

La imagen pesa 8,4 GB porque incluye librerías para GPU (NVIDIA/AMD); no hay imagen oficial solo para CPU.

## API de Whisper

`POST http://localhost:9000/transcribe` (desde n8n: `http://whisper:9000/transcribe`), cuerpo `multipart/form-data` con el campo `file`.

| Parámetro (query) | Valores | Por defecto | Efecto |
|---|---|---|---|
| `language` | `es`, `en`, `fr`… o `auto` | `es` | Idioma del audio. `auto` deja que Whisper lo detecte escuchando **solo los primeros 30 s** |
| `transcriptType` | `segment`, `word` | `segment` | Marcas de tiempo por frase o por palabra |
| `returnTimestamps` | `true`, `false` | `false` | Añade inicio/fin de cada fragmento (útil para subtítulos) |
| `origen` | texto | `api` | Cómo se muestra en el historial (`formulario`, `carpeta`…) |

Respuesta (`id` es la entrada del historial: `http://localhost:9000/#/t/<id>`):

```json
{ "language": "es", "id": "20261027-092850-62a48d", "transcription": "Hola, esto es una prueba ...", "timestamps": [ ... ] }
```

La petición espera a que termine la transcripción, incluida la espera en cola si hay otros audios delante.

Prueba desde PowerShell (sin n8n):

```powershell
# Hace falta iniciar sesión
Invoke-RestMethod http://localhost:9000/api/sesion -Method Post -ContentType application/json -SessionVariable s -Body (@{usuario='ana'; clave='...'} | ConvertTo-Json)
$cookie = $s.Cookies.GetCookies('http://localhost:9000')['transcriptor_sesion'].Value
curl.exe -b "transcriptor_sesion=$cookie" -F "file=@C:\ruta\mi-audio.mp3" "http://localhost:9000/transcribe?language=es"
```

n8n no necesita sesión: `main.py` lo reconoce por su dirección en la red interna de Docker (`is_n8n`), y solo para `/transcribe` y para guardar actas.

Detalles de `main.py`:
- El modelo se carga una vez al arrancar (`WhisperModel(...)`), con **un hilo por núcleo real** del procesador (`physical_cores()`): en un portátil de 4 núcleos / 8 hilos, usar 8 lo hacía 2,4 veces más lento. Búsqueda simple (`beam_size=1`, como hacía openai-whisper) y filtro de silencios activado.
- Cada audio recibido (de la interfaz o de n8n) se guarda en `shared-data\historial\<id>\` junto con su transcripción; se borra al borrar la entrada desde la interfaz.
- Se procesa un audio cada vez en un hilo de trabajo; el resto espera en una cola compartida.
- El endpoint `/ffmpeg` del proyecto original se ha **eliminado**: permitía ejecutar comandos arbitrarios.

## Datos y persistencia

| Dónde | Qué contiene | Se borra con… |
|---|---|---|
| `shared-data\historial\` (carpeta normal) | Audio + datos (`datos.json`) de cada transcripción | Al borrarla desde la interfaz. El **audio** solo, a los 90 días (`AUDIO_DIAS`) |
| `shared-data\transcripciones\` (carpeta normal) | Copia `.txt` de cada transcripción | Al borrarla desde la interfaz |
| `shared-data\audios\` | Audios para el flujo por carpeta | Nunca automáticamente |
| Volumen `transcriptor_postgres_storage` | Flujos, cuenta n8n, ejecuciones | `4-DESINSTALAR.bat` (`down -v`) |
| Volumen `transcriptor_n8n_storage` | Configuración interna de n8n | `4-DESINSTALAR.bat` |
| Volumen `transcriptor_whisper_storage` | Modelo descargado | `4-DESINSTALAR.bat` |
| Volumen `transcriptor_ollama_storage` | Modelo de IA de las actas (2,5 GB) | `4-DESINSTALAR.bat` |
| `shared-data\actas\` (carpeta normal) | Actas generadas (`.md`) | Nunca automáticamente |
| `shared-data\historial\notion.json` | Página de Notion elegida, id de la tabla «Actas» y a quién se avisó la última vez | Nunca automáticamente |
| `.env` | Claves aleatorias de esta instalación | `4-DESINSTALAR.bat` |

Todos los contenedores tienen `restart: unless-stopped`: si Docker Desktop arranca con Windows, el transcriptor también (salvo que se haya parado con `3-PARAR.bat`).

## Seguridad

| Medida | Motivo |
|---|---|
| Claves aleatorias por instalación (`.env` generado) | El `.env` original traía contraseñas públicas de ejemplo |
| `.env` fuera del ZIP y en `.gitignore` | Cada instalación tiene sus propias claves; no se comparten |
| Puertos ligados a `127.0.0.1` | Evita que otros equipos de la Wi-Fi accedan a n8n o a la API |
| `/ffmpeg` eliminado | Ejecución remota de comandos (la comprobación `startswith("ffmpeg ")` se salta con `;` porque usa `shell=True`) |
| Ids del historial validados con una expresión regular | Nadie puede pedir `/api/transcripciones/../../etc` y leer archivos fuera del historial |
| Interfaz sin recursos externos | No hay peticiones a Internet desde la página |
| `N8N_RESTRICT_FILE_ACCESS_TO=/shared` | n8n solo puede leer/escribir en `shared-data` |
| Telemetría de n8n desactivada | Privacidad |
| Envío a Notion / correo solo con un botón | El acta sale del equipo únicamente cuando el usuario la ha revisado y decide enviarla |
| Llamadas: WebSocket solo con sesión y desde la misma dirección (`Origin`); solo puede llamar o unirse quien está activo en ese chat o grupo | Una web ajena no puede usar la sesión para llamar, y nadie entra en llamadas de conversaciones que no son suyas |
| Audio y vídeo de las llamadas de navegador a navegador (WebRTC, cifrado), sin grabar | El servidor solo guarda el historial |
| Transcripción en directo: opcional, visible para todos («Transcribiendo»); cada navegador envía solo su micrófono y solo si no está silenciado; se procesa con el Whisper del equipo y se guarda solo el texto | La voz no sale a ningún servicio externo ni se graba. Solo quien está en la llamada puede activarla o enviar audio, y el texto solo lo abren quienes participaron o fueron llamados |
| Grabar una reunión: el texto en directo va solo al Whisper del equipo, con sesión y misma dirección (`Origin`), y no se guarda | Igual que en las llamadas: la voz no sale del equipo |
| Compartir: solo en chats o grupos en los que se está; quien la recibe solo puede leer (todo lo que no es `GET` da `403`) y deja de verla si sale del grupo o se deja de compartir | Nadie cambia o borra lo de otra persona, y el acceso dura lo que dura la pertenencia al grupo |
| Audios borrados a los 90 días (`AUDIO_DIAS`) | Menos datos personales (las voces) guardados de lo necesario; el texto se conserva |
| Avisos del sistema creados en el propio dispositivo, sin *web push*, y sin el texto de los mensajes | No pasan por servidores de Google, Apple o Mozilla, y no se leen en la pantalla de bloqueo |
| *Service worker* sin caché | Ni la app ni las transcripciones se quedan guardadas en el móvil |
| Secretos de Notion y correo solo en n8n (`CREDENCIAL_NOTION` / `CREDENCIAL_CORREO` en los JSON) | No están en el repositorio, el ZIP ni la interfaz |

La **interfaz pide usuario y contraseña** (ver [INTERFAZ.md](INTERFAZ.md#cuentas)). Los **formularios de n8n no**: es aceptable porque solo son accesibles desde el propio equipo. Si algún día se publica la interfaz en Internet, publicar solo el puerto 9000, siempre con HTTPS, y no el 5678 ni el 11434.

## Cambiar el modelo o usar GPU

Se ajusta con variables de entorno del servicio `whisper` en `docker-compose.yml` (bloque `environment:`), sin reconstruir la imagen; después `docker compose up -d whisper`:

| Variable | Por defecto | Efecto |
|---|---|---|
| `WHISPER_MODEL` | `base` | `small` es más preciso pero unas 3 veces más lento (medido: 42,7 s para el audio de 3 min 24 s, frente a 13,5 s); `medium` es mucho más lento en CPU. Se descarga la primera vez |
| `WHISPER_BEAM` | `1` | `5` busca más alternativas: medido el doble de lento sin mejorar el resultado |
| `WHISPER_THREADS` | núcleos reales | Forzar el número de hilos |
| `AUDIO_DIAS` | `90` | Días tras los que se borra el audio de cada transcripción (`0` = nunca) |
| `PREGUNTAS_TOKENS` | `3000` | Hasta cuántos *tokens* la transcripción se manda entera al preguntar a la IA (más larga: solo los fragmentos relacionados) |
| `ACTA_CONTEXTO_TOKENS` / `ACTA_TROZO_TOKENS` | `32768` / `9000` | A partir de cuántos *tokens* el acta se hace por partes, y tamaño de cada parte |

Las transcripciones anteriores conservan el modelo con que se hicieron (campo `modelo`).

- **GPU NVIDIA**: faster-whisper puede usar CUDA (`device="cuda"` en `main.py`, con las librerías cuBLAS y cuDNN en la imagen) y descomentar el bloque `deploy:` de `docker-compose.yml`. No probado en este proyecto.
