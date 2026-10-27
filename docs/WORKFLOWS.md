# Flujos de n8n (workflows)

El proyecto incluye dos flujos en `workflow/`. El instalador los importa solo; este documento sirve para **entenderlos, modificarlos o reconstruirlos a mano** en el editor de n8n (http://localhost:5678).

| Archivo | Nombre en n8n | ID | Cómo se dispara | Estado tras instalar |
|---|---|---|---|---|
| `formulario-transcribir.json` | Formulario web para transcribir audio | `Dbqa9QP06vsMRI5I` | Formulario en `/form/transcribir` | **Publicado** (activo) |
| `transcribir-audios.json` | Transcribir audios con Whisper | `CeoTqc1yeGU1nGMg` | Botón *Execute workflow* | Sin publicar (no hace falta) |

Los IDs están fijados en los JSON: así reimportar **sustituye** el flujo en vez de crear un duplicado, y el instalador sabe qué ID publicar.

---

## 1. Formulario web para transcribir audio

```
Formulario ─► Transcribir con Whisper ─► Convertir a texto ─► Guardar transcripción ─► Mostrar resultado
(Form Trigger)   (HTTP Request)           (Convert to File)     (Read/Write Files)        (Form: completion)
```

### Nodo 1 · Formulario — `n8n-nodes-base.formTrigger` v2.2

| Parámetro | Valor |
|---|---|
| Form Title | `Transcribir audio` |
| Form Description | Texto explicativo (el audio no sale del equipo, tiempo aproximado, no cerrar la página) y un enlace HTML a la interfaz completa (`<a href="http://localhost:9000">`). Admite HTML básico |
| Campo 1 | Etiqueta `Audio`, tipo **File**, un solo archivo, obligatorio, tipos `.mp3,.wav,.m4a,.ogg,.flac,.webm,.mp4` |
| Campo 2 | Etiqueta `Idioma del audio (si no eliges ninguno: Español)`, tipo **Dropdown**, opcional, opciones `Español`, `Inglés`, `Detección automática` |
| Options → **Path** | `transcribir` |
| Options → Button Label | `Transcribir` |
| Options → Append n8n Attribution | **Desactivado** (quita "Form automated with n8n") |
| Options → Custom Form Styling | CSS que redefine las variables de n8n (`--color-submit-btn-bg`, `--font-family`, radios…) con los colores de la interfaz web |

> ⚠️ En n8n 2.x la ruta personalizada va en **Options → Path**. Si no se pone ahí, el formulario queda en `/form/<webhookId>` y `/form/transcribir` devuelve 404.

> ⚠️ El archivo subido llega como binario cuya **clave es la etiqueta del campo** (`Audio`), no `data`. Por eso los nodos siguientes usan `Object.keys($binary)[0]` / `Object.values(...)[0]` y no dependen del nombre exacto.

### Nodo 2 · Transcribir con Whisper — `n8n-nodes-base.httpRequest` v4.2

| Parámetro | Valor |
|---|---|
| Method | `POST` |
| URL | `http://whisper:9000/transcribe` (nombre del contenedor, no `localhost`) |
| Send Query Parameters | `origen` = `formulario` (para el historial) y `language` = expresión de abajo |
| Send Body | Sí, `Form-Data` (multipart) |
| Body parameter | Tipo **n8n Binary File**, nombre `file`, *Input Data Field Name* = `{{ Object.keys($binary)[0] }}` |
| Options → Timeout | `1800000` ms (30 min) |

Expresión del idioma (traduce la opción del desplegable a código; si no se eligió nada, español):

```js
{{ { 'Español': 'es', 'Inglés': 'en', 'Detección automática': 'auto' }[$json['Idioma del audio (si no eliges ninguno: Español)']] ?? 'es' }}
```

> Si cambias la etiqueta del desplegable, cambia también el nombre dentro de `$json['...']`.

Salida: `{ "language": "es", "id": "<id del historial>", "transcription": "..." }`.

### Nodo 3 · Convertir a texto — `n8n-nodes-base.convertToFile` v1.1

| Parámetro | Valor |
|---|---|
| Operation | **Convert to Text File** (`toText`) |
| Text Input Field | `transcription` |
| Options → File Name | `{{ Object.values($('Formulario').item.binary)[0].fileName.replace(/\.[^.]+$/, '') }}.txt` |

Resultado: binario `data` = `<nombre-del-audio-sin-extensión>.txt`.

### Nodo 4 · Guardar transcripción — `n8n-nodes-base.readWriteFile` v1

| Parámetro | Valor |
|---|---|
| Operation | **Write File to Disk** |
| File Path and Name | `/shared/transcripciones/{{ Object.values($('Formulario').item.binary)[0].fileName.replace(/\.[^.]+$/, '') }}.txt` |
| Input Binary Field | `data` |

Si ya existe un `.txt` con ese nombre, se sobrescribe.

### Nodo 5 · Mostrar resultado — `n8n-nodes-base.form` v1

| Parámetro | Valor |
|---|---|
| Page Type / Operation | **Form Ending** (`completion`) |
| On n8n Form Submission | **Return Binary File** (`returnBinary`) |
| Input Data Field Name | `data` |
| Completion Title | `Transcripción lista` |
| Completion Message | `{{ $('Transcribir con Whisper').item.json.transcription.trim() }}` + nota de descarga + enlace `http://localhost:9000/#/t/{{ $('Transcribir con Whisper').item.json.id }}` ("Abrir en la interfaz completa") |
| Options | Sin atribución de n8n y el mismo CSS que el formulario |

`returnBinary` es lo que hace que el navegador **descargue el `.txt` automáticamente** a la vez que muestra el texto.

---

## 2. Transcribir audios con Whisper (por carpeta)

```
Ejecutar manualmente ─► Leer audios ─► Transcribir con Whisper ─► Convertir a texto ─► Guardar transcripción
```

| Nodo | Tipo | Configuración clave |
|---|---|---|
| Ejecutar manualmente | `manualTrigger` v1 | — |
| Leer audios | `readWriteFile` v1, *Read File(s) From Disk* | File Selector: `/shared/audios/*.{mp3,wav,m4a,ogg,flac,webm,mp4}` → un elemento por audio, binario `data` |
| Transcribir con Whisper | `httpRequest` v4.2 | Igual que en el formulario, pero binario fijo `data`, `origen` = `carpeta` y **sin** parámetro `language` (la API usa `es` por defecto) |
| Convertir a texto | `convertToFile` v1.1 | `toText` de `transcription`; nombre `{{ $('Leer audios').item.binary.data.fileName.replace(/\.[^.]+$/, '') }}.txt` |
| Guardar transcripción | `readWriteFile` v1, *Write File to Disk* | `/shared/transcripciones/<mismo nombre>.txt` |

Uso: copiar audios en `shared-data\audios`, abrir el flujo y pulsar **Execute workflow**. Procesa **todos** los audios de la carpeta cada vez (no recuerda cuáles ya hizo). Cada audio aparece también en el historial de la interfaz con origen "Carpeta".

> Desde que existe la interfaz web (que admite varios audios a la vez), este flujo sirve sobre todo como **ejemplo** y como base para automatizaciones.

---

## Modificar un flujo con seguridad

1. Edítalo en http://localhost:5678 y pruébalo.
2. Si es el formulario, pulsa **Publish** para que los cambios se apliquen a `/form/transcribir`.
3. Para compartir el cambio con el grupo: menú `···` → **Download**, y sustituye el JSON de `workflow/`. Antes de guardarlo comprueba que conserva su `"id"` original (si no, añádelo como primera clave) y pon `"active": false` (el instalador lo publica).
4. Regenera el ZIP ([SCRIPTS.md](SCRIPTS.md#regenerar-el-zip)).

Importar a mano desde terminal (en la carpeta del proyecto):

```powershell
docker compose cp .\workflow\formulario-transcribir.json n8n:/tmp/f.json
docker compose exec -T -e N8N_RUNNERS_BROKER_PORT=5690 n8n n8n import:workflow --input=/tmp/f.json
docker compose exec -T -e N8N_RUNNERS_BROKER_PORT=5690 n8n n8n publish:workflow --id=Dbqa9QP06vsMRI5I
docker compose restart n8n
```

- `N8N_RUNNERS_BROKER_PORT=5690`: el n8n en marcha ya ocupa el 5679; sin esto los comandos fallan con "port in use".
- El **reinicio es obligatorio**: n8n solo carga los cambios de flujos importados/publicados por terminal al arrancar.

## Ideas de ampliación

| Idea | Cómo |
|---|---|
| **Resumen de reuniones** (puntos clave, decisiones, tareas) | Añadir un nodo de IA tras "Transcribir con Whisper". Gratis y privado: contenedor **Ollama** con un modelo pequeño (lento en CPU, hay que resumir por trozos en audios largos). De pago y rápido: API de Claude, OpenAI o Gemini (céntimos por reunión, pero el texto sale del equipo) |
| Audios de más de 2 h | Subir el *Timeout* del nodo HTTP (p. ej. `7200000` = 2 h) |
| Subtítulos `.srt` | Llamar con `returnTimestamps=true` y convertir los fragmentos con un nodo Code |
| Automático al dejar un audio en la carpeta | Sustituir el disparador manual por *Local File Trigger* o por un *Schedule Trigger* que revise la carpeta |
| No repetir audios ya procesados | Mover cada audio a `shared-data\procesados` tras transcribirlo |
