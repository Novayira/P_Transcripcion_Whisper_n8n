# Interfaz web y API

La interfaz principal (`http://localhost:9000`) la sirve el **mismo contenedor de Whisper**: no hay servidor web aparte ni dependencias externas. Funciona sin Internet: no carga fuentes, librerías ni iconos de fuera.

| Archivo | Qué contiene |
|---|---|
| `whisper/app/main.py` | API (FastAPI): cola de trabajos, historial, edición, exportación y el endpoint `/transcribe` que usa n8n |
| `whisper/app/static/index.html` | Esqueleto de la página (cabecera, pestañas, contenedor) |
| `whisper/app/static/styles.css` | Estilos. Colores como variables CSS, con modo claro, oscuro automático y oscuro manual (`data-theme`) |
| `whisper/app/static/app.js` | Lógica de la página en JavaScript puro (sin frameworks) |

## Cómo funciona

```
Navegador                         Contenedor whisper
─────────                         ─────────────────────────────────────────────
Soltar audios ──POST /api/transcripciones──► guarda audio + datos.json ──► cola
                                                                          │
Cada 1,5 s (si hay trabajos) ◄── GET /api/transcripciones ◄── progreso ◄──┤
                                                                          ▼
                                                     hilo de trabajo: Whisper (uno cada vez)
                                                                          │
                                               segmentos + texto ─► datos.json + .txt
n8n (formulario/carpeta) ──POST /transcribe──► misma cola; espera y responde como antes
```

### Cola
- Un único **hilo de trabajo** procesa las transcripciones de una en una (Whisper ya usa todos los núcleos; dos a la vez irían más lentas).
- Las peticiones de n8n a `/transcribe` entran en la **misma cola** y esperan su turno; así nunca compiten con la interfaz.
- Si el servicio se reinicia (apagar el portátil, `3-PARAR.bat`…), al arrancar **reanuda** lo que quedó en cola o a medias (empieza ese audio de nuevo).

### Progreso real
Whisper informa del avance mediante la librería `tqdm`. `main.py` sustituye `tqdm` dentro del módulo `whisper.transcribe` por una clase propia (`_ProgressBar`) que anota cuántos fotogramas de audio lleva. Se obtiene así el porcentaje real, y el tiempo restante se calcula con lo que ha tardado hasta ahora. Antes de que haya progreso se estima con la proporción media *tiempo de proceso / duración* medida en ese equipo (`/api/estado → ratio`).

> El módulo se toma de `sys.modules["whisper.transcribe"]` porque `whisper.transcribe` también es el nombre de una **función** y `import whisper.transcribe as x` devuelve la función.

### Almacenamiento

```
shared-data/
├── historial/
│   └── 20261027-092850-62a48d/      ← id = fecha UTC + 6 caracteres aleatorios
│       ├── audio.wav                ← audio original (para el reproductor)
│       └── datos.json               ← metadatos + frases
└── transcripciones/
    └── reunion.txt                  ← copia en texto plano
```

`datos.json` (los comentarios `//` son solo explicativos):

```jsonc
{
 "id": "20261027-092850-62a48d",
 "nombre": "Reunión de prueba",          // editable
 "archivo_original": "reunion.wav",
 "archivo_audio": "audio.wav",
 "archivo_txt": "reunion.txt",           // nombre dentro de transcripciones/
 "origen": "web",                        // web | formulario | carpeta | api
 "idioma_solicitado": "es",              // lo que se pidió (o "auto")
 "idioma": "es",                         // lo que usó Whisper
 "modelo": "base",
 "estado": "lista",                      // en_cola | procesando | lista | error
 "error": null,
 "creado": "2026-10-27T09:28:50Z",       // UTC; el navegador lo muestra en hora local
 "terminado": "...", "modificado": "...",
 "duracion": 101.9,                      // segundos de audio
 "segundos_proceso": 23.8,
 "editado": true,
 "texto": "...",                         // frases unidas por saltos de línea
 "segmentos": [ { "inicio": 0.0, "fin": 5.0, "texto": "..." } ]
}
```

- Se escribe de forma **atómica** (`datos.json.tmp` y renombrar) para no dejar archivos a medias si se apaga el equipo.
- `.txt`: desde la interfaz web se crea `nombre.txt` o, si ya existe, `nombre (2).txt`…, para no pisar transcripciones anteriores. Desde n8n se mantiene el comportamiento de siempre: el propio flujo escribe `nombre.txt` (y lo sobrescribe).
- Al **editar**, se reescribe también el `.txt`. Al **borrar**, se eliminan la carpeta del historial y su `.txt`.
- El contenedor de Whisper se ejecuta como `root` y n8n como el usuario `node`; por eso `main.py` usa `os.umask(0)` para que los archivos que crea los pueda sobrescribir n8n.

## API

Todas las respuestas son JSON salvo el audio y las exportaciones. Documentación interactiva: http://localhost:9000/docs

| Método y ruta | Uso |
|---|---|
| `GET /` | La interfaz web |
| `GET /api/estado` | `{modelo, en_cola, procesando, ratio}` |
| `GET /api/transcripciones` | Lista (sin frases) ordenada de más nueva a más antigua. Incluye `vista_previa`, y en las activas `progreso` (0-1), `segundos_procesando` o `posicion_cola` |
| `POST /api/transcripciones` | Subir un audio. *multipart*: `file`, `idioma` (`es`, `en`, `auto`…). Devuelve la entrada en `en_cola` |
| `GET /api/transcripciones/{id}` | Entrada completa con `segmentos` |
| `PUT /api/transcripciones/{id}` | Editar. JSON `{ "nombre": "...", "segmentos": ["texto frase 1", "texto frase 2", ...] }`; mismo número de frases (se conservan los tiempos) |
| `DELETE /api/transcripciones/{id}` | Borrar (o cancelar si está en cola). `409` si se está procesando |
| `GET /api/transcripciones/{id}/audio` | El audio (admite *Range*, para poder saltar en el reproductor) |
| `GET /api/transcripciones/{id}/exportar?formato=txt\|srt\|docx` | Descarga con el nombre de la transcripción |
| `POST /transcribe` | API original para n8n (ver [ARQUITECTURA.md](ARQUITECTURA.md#api-de-whisper)); ahora también guarda en el historial. Parámetro extra `origen` |

## La página (`app.js`)

Estructura del código, de arriba abajo:

| Bloque | Qué hace |
|---|---|
| `state` | Lista de transcripciones, subidas pendientes, ids subidos en esta sesión (`sessionStorage`), transcripción abierta, modo edición |
| Utilidades | `el()` crea elementos del DOM de forma segura (nunca inserta texto como HTML), iconos SVG, formatos de fecha/duración en español |
| `poll()` | Pide la lista cada 1,5 s si hay trabajos en curso y cada 10 s si no; actualiza el contador del historial, el título de la pestaña (`(42 %) Transcriptor`) y la vista actual |
| Subidas | `addFiles()` valida la extensión; `pumpUploads()` sube los archivos **de uno en uno** con `XMLHttpRequest` (para tener progreso de subida) |
| `viewTranscribe` | Zona para soltar audios, idioma (se recuerda en `localStorage`) y lista "En curso y recientes" |
| `viewHistory` | Buscador (nombre y texto) y lista agrupada por día (Hoy, Ayer, fecha) |
| `viewDetail` | Cabecera con acciones, reproductor fijo arriba, frases. Búsqueda binaria de la frase que suena; "Seguir el audio" desplaza la vista. Edición con `contenteditable` (Enter bloqueado, pegado como texto plano) |
| `route()` | Navegación por `#/transcribir`, `#/historial`, `#/t/<id>`. Avisa si hay cambios sin guardar |
| Tema | Botón luna/sol; la elección se guarda en `localStorage` |

`localStorage`/`sessionStorage` solo guardan preferencias del navegador (tema, idioma, "seguir el audio", lista de la sesión). Los datos de verdad están siempre en el servidor.

## Modificar la interfaz

1. Edita los archivos de `whisper/app/static/` o `main.py`.
2. Para probar sin reconstruir la imagen:
   ```powershell
   docker cp .\whisper\app\. transcriptor-whisper-1:/app/
   docker restart transcriptor-whisper-1
   ```
   (Si solo cambias `static/`, basta con el `docker cp` y recargar la página).
3. Cuando funcione, reconstruye para que el cambio sea permanente:
   ```powershell
   docker build -t transcriptor-whisper .\whisper
   docker compose up -d
   ```
4. Si añades una librería de Python, fíjala con su versión en el `Dockerfile`.

### Ideas
- Botón **Resumir** en la vista de detalle: llamaría a un nuevo endpoint que envíe `texto` a un modelo de lenguaje (Ollama local o una API). Ver [WORKFLOWS.md](WORKFLOWS.md#ideas-de-ampliación).
- Buscar dentro de una transcripción abierta y resaltar coincidencias.
- Distinguir quién habla (diarización) con una librería adicional como `pyannote` (pesada en CPU).
