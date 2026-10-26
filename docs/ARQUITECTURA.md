# Arquitectura

Cómo están conectadas las piezas, dónde se guarda cada cosa y por qué está configurado así.

## Vista general

```
                      Tu portátil (Windows)
 ┌───────────────────────────────────────────────────────────────────┐
 │  Navegador                                                        │
 │     │ http://localhost:5678/form/transcribir                      │
 │     ▼                                                             │
 │  Docker Desktop (WSL2) — proyecto "transcriptor"                  │
 │  ┌─────────────────────────────────────────────────────────────┐  │
 │  │ red interna: video-kit-network                              │  │
 │  │                                                             │  │
 │  │  ┌──────────┐  guarda flujos,  ┌──────────────┐             │  │
 │  │  │ postgres │◄─ usuarios y ───┤     n8n      │◄── :5678    │  │
 │  │  │ (16)     │   ejecuciones    │   2.44.6     │             │  │
 │  │  └──────────┘                  └──────┬───────┘             │  │
 │  │                                       │ POST multipart      │  │
 │  │                                       │ http://whisper:9000 │  │
 │  │                                       ▼   /transcribe       │  │
 │  │                                ┌──────────────┐             │  │
 │  │                                │   whisper    │◄── :9000    │  │
 │  │                                │ FastAPI+base │             │  │
 │  │                                └──────────────┘             │  │
 │  │        /shared (n8n y whisper)                              │  │
 │  └────────────────┬────────────────────────────────────────────┘  │
 │                   │  carpeta montada                              │
 │  C:\Transcriptor\shared-data\  (audios\, transcripciones\)        │
 └───────────────────────────────────────────────────────────────────┘
```

Los puertos `5678` y `9000` se publican **solo en `127.0.0.1`**: nadie de la red local puede usarlos.

## Componentes

### Postgres (`postgres:16-alpine`)
Base de datos de n8n: guarda los flujos, la cuenta de usuario, las credenciales (cifradas con `N8N_ENCRYPTION_KEY`) y el historial de ejecuciones. No se publica ningún puerto. Tiene un *healthcheck* (`pg_isready`) y n8n espera a que esté sano antes de arrancar.

> n8n muestra el aviso `Postgres 16 is outside the supported range`. Es solo un aviso; funciona. En una instalación nueva se podría usar `postgres:17-alpine` (en una existente requiere migrar datos).

### n8n (`n8nio/n8n:2.44.6`)
Herramienta de automatización con editor visual. Aquí aloja el **formulario web** y los dos **flujos** (ver [WORKFLOWS.md](WORKFLOWS.md)). Variables relevantes de `docker-compose.yml`:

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

### Whisper (imagen propia, `whisper/Dockerfile`)
Modelo de voz a texto de OpenAI envuelto en una API web mínima.

| Capa | Versión | Nota |
|---|---|---|
| Imagen base | `python:3.10-slim` | + `ffmpeg` (decodifica cualquier formato de audio/vídeo) y `git` |
| PyTorch | `2.14.1` (índice **CPU**) | La versión por defecto arrastra varios GB de librerías NVIDIA CUDA inútiles sin GPU |
| FastAPI / Uvicorn | `0.159.1` / `0.54.0` | Servidor web de la API |
| Whisper | commit `86098128c0b4f24f0e2aa2994de830614b474227` | Fijado para que todos instalen lo mismo |
| Modelo | `base` (~140 MB) | Se descarga al primer arranque y se guarda en el volumen `whisper_storage` |

## API de Whisper

`POST http://localhost:9000/transcribe` (desde n8n: `http://whisper:9000/transcribe`), cuerpo `multipart/form-data` con el campo `file`.

| Parámetro (query) | Valores | Por defecto | Efecto |
|---|---|---|---|
| `language` | `es`, `en`, `fr`… o `auto` | `es` | Idioma del audio. `auto` deja que Whisper lo detecte escuchando **solo los primeros 30 s** |
| `transcriptType` | `segment`, `word` | `segment` | Marcas de tiempo por frase o por palabra |
| `returnTimestamps` | `true`, `false` | `false` | Añade inicio/fin de cada fragmento (útil para subtítulos) |

Respuesta:

```json
{ "language": "es", "transcription": " Hola, esto es una prueba ...", "timestamps": [ ... ] }
```

Prueba desde PowerShell (sin n8n):

```powershell
curl.exe -F "file=@C:\ruta\mi-audio.mp3" "http://localhost:9000/transcribe?language=es"
```

Detalles de `main.py`:
- El modelo se carga una vez al arrancar (`whisper.load_model("base")`).
- Cada audio recibido se guarda en `/shared/<nombre>` (raíz de `shared-data`) y **no se borra** (la línea `os.remove` está comentada).
- La API procesa un audio cada vez; peticiones simultáneas esperan su turno.
- El endpoint `/ffmpeg` del proyecto original está **desactivado**: permitía ejecutar comandos arbitrarios.

## Datos y persistencia

| Dónde | Qué contiene | Se borra con… |
|---|---|---|
| `shared-data\transcripciones\` (carpeta normal) | Todos los `.txt` | Nunca automáticamente |
| `shared-data\audios\` | Audios para el flujo por carpeta | Nunca automáticamente |
| `shared-data\` (raíz) | Copia de cada audio que recibió Whisper | Nunca automáticamente (borrar a mano) |
| Volumen `transcriptor_postgres_storage` | Flujos, cuenta n8n, ejecuciones | `4-DESINSTALAR.bat` (`down -v`) |
| Volumen `transcriptor_n8n_storage` | Configuración interna de n8n | `4-DESINSTALAR.bat` |
| Volumen `transcriptor_whisper_storage` | Modelo descargado | `4-DESINSTALAR.bat` |
| `.env` | Claves aleatorias de esta instalación | `4-DESINSTALAR.bat` |

Todos los contenedores tienen `restart: unless-stopped`: si Docker Desktop arranca con Windows, el transcriptor también (salvo que se haya parado con `3-PARAR.bat`).

## Seguridad

| Medida | Motivo |
|---|---|
| Claves aleatorias por instalación (`.env` generado) | El `.env` original traía contraseñas públicas de ejemplo |
| `.env` fuera del ZIP y en `.gitignore` | Cada instalación tiene sus propias claves; no se comparten |
| Puertos ligados a `127.0.0.1` | Evita que otros equipos de la Wi-Fi accedan a n8n o a la API |
| `/ffmpeg` desactivado | Ejecución remota de comandos (la comprobación `startswith("ffmpeg ")` se salta con `;` porque usa `shell=True`) |
| `N8N_RESTRICT_FILE_ACCESS_TO=/shared` | n8n solo puede leer/escribir en `shared-data` |
| Telemetría de n8n desactivada | Privacidad |

El formulario **no pide contraseña**; es aceptable porque solo es accesible desde el propio equipo.

## Cambiar el modelo o usar GPU

- **Modelo más preciso**: en `whisper/app/main.py` cambiar `"base"` por `"small"` (≈ 2-3 veces más lento) o `"medium"` (mucho más lento en CPU, necesita ~5 GB de RAM). Después reconstruir: `$env:COMPOSE_BAKE="false"; docker compose up -d --build whisper`.
- **GPU NVIDIA**: quitar `--index-url .../cpu` del `Dockerfile` (instalar torch con CUDA) y descomentar el bloque `deploy:` de `docker-compose.yml`. No probado en este proyecto.
