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
Modelo de voz a texto de OpenAI envuelto en una aplicación FastAPI que ofrece:

- la **interfaz web** principal y su API (cola, historial, edición, exportación): ver [INTERFAZ.md](INTERFAZ.md);
- el endpoint `/transcribe` que usan los flujos de n8n.

| Capa | Versión | Nota |
|---|---|---|
| Imagen base | `python:3.10-slim` | + `ffmpeg` (decodifica cualquier formato de audio/vídeo) y `git` |
| PyTorch | `2.14.1` (índice **CPU**) | La versión por defecto arrastra varios GB de librerías NVIDIA CUDA inútiles sin GPU |
| FastAPI / Uvicorn | `0.159.1` / `0.54.0` | Servidor web de la API |
| Whisper | commit `86098128c0b4f24f0e2aa2994de830614b474227` | Fijado para que todos instalen lo mismo |
| python-docx | `1.1.2` | Exportación a Word |
| Modelo | `base` (~140 MB) | Se descarga al primer arranque y se guarda en el volumen `whisper_storage` |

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
curl.exe -F "file=@C:\ruta\mi-audio.mp3" "http://localhost:9000/transcribe?language=es"
```

Detalles de `main.py`:
- El modelo se carga una vez al arrancar (`whisper.load_model("base")`).
- Cada audio recibido (de la interfaz o de n8n) se guarda en `shared-data\historial\<id>\` junto con su transcripción; se borra al borrar la entrada desde la interfaz.
- Se procesa un audio cada vez en un hilo de trabajo; el resto espera en una cola compartida.
- El endpoint `/ffmpeg` del proyecto original se ha **eliminado**: permitía ejecutar comandos arbitrarios.

## Datos y persistencia

| Dónde | Qué contiene | Se borra con… |
|---|---|---|
| `shared-data\historial\` (carpeta normal) | Audio + datos (`datos.json`) de cada transcripción | Al borrarla desde la interfaz |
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
| Secretos de Notion y correo solo en n8n (`CREDENCIAL_NOTION` / `CREDENCIAL_CORREO` en los JSON) | No están en el repositorio, el ZIP ni la interfaz |

Ni la interfaz ni el formulario **piden contraseña**; es aceptable porque solo son accesibles desde el propio equipo.

## Cambiar el modelo o usar GPU

- **Modelo más preciso**: en `whisper/app/main.py` cambiar `"base"` por `"small"` (≈ 2-3 veces más lento) o `"medium"` (mucho más lento en CPU, necesita ~5 GB de RAM). Después reconstruir: `docker build -t transcriptor-whisper .\whisper; docker compose up -d`. Las transcripciones anteriores conservan el modelo con que se hicieron (campo `modelo`).
- **GPU NVIDIA**: quitar `--index-url .../cpu` del `Dockerfile` (instalar torch con CUDA) y descomentar el bloque `deploy:` de `docker-compose.yml`. No probado en este proyecto.
