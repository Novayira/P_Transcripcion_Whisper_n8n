# Interfaz web y API

La interfaz principal (`http://localhost:9000`) la sirve el **mismo contenedor de Whisper**: no hay servidor web aparte ni dependencias externas. Funciona sin Internet: no carga fuentes, librerías ni iconos de fuera. La tipografía (Archivo, licencia SIL Open Font) va incluida en `static/fonts/`.

| Archivo | Qué contiene |
|---|---|
| `whisper/app/main.py` | API (FastAPI): cola de trabajos, historial, edición, exportación y el endpoint `/transcribe` que usa n8n |
| `whisper/app/auth.py` | Cuentas y sesiones (ver [Cuentas](#cuentas)) |
| `whisper/app/chat.py`, `static/chat.js` | Chats y grupos (ver [Chat y grupos](#chat-y-grupos)) |
| `whisper/app/static/entrar.html`, `entrar.js` | Página para entrar o crear una cuenta |
| `whisper/app/static/llamadas.js` | Llamadas: conexión WebSocket, aviso de llamada entrante, pantalla de la llamada (WebRTC), panel de la transcripción en directo (con el idioma), aviso «Llamada transcrita» al colgar y sección «Llamadas» |
| `whisper/app/static/voz.js` | Micrófono cortado en frases para la transcripción en directo (`AudioWorklet` a 16 kHz y detección de voz). Lo usan las llamadas y la grabación de reuniones |
| `whisper/app/directo.py`, `static/grabar.js` | **Grabar una reunión** (ver [Grabar una reunión](#grabar-una-reunión)) |
| `whisper/app/voces.py` | **Distinguir quién habla** con sherpa-onnx (ver [Voces](#voces-quién-habla)) |
| `whisper/app/static/avisos.js`, `sw.js`, `manifest.webmanifest`, `iconos/` | App instalable (PWA) y avisos del sistema (ver [App instalable y avisos](#app-instalable-y-avisos)) |
| `whisper/app/static/index.html` | Esqueleto de la página: menú lateral con secciones y cuenta (en pantallas de menos de 900 px pasa a barra superior + barra de pestañas inferior) y contenedor |
| `whisper/app/static/styles.css` | Estilos. Paleta sobria (blanco/negro con rojo `--signal` para lo activo) en variables CSS, con modo claro, oscuro automático y oscuro manual (`data-theme`) |
| `whisper/app/static/fonts/archivo.woff2` | Tipografía Archivo (subconjunto latino), servida localmente |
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
faster-whisper entrega las frases una a una mientras transcribe. `main.py` anota hasta qué segundo del audio va (el final de la última frase) y lo divide por la duración: es el porcentaje real, y el tiempo restante se calcula con lo que ha tardado hasta ahora. Antes de que haya progreso se estima con la proporción media *tiempo de proceso / duración* de las transcripciones hechas con el **modelo actual** en ese equipo (`/api/estado → ratio`).

### Actas con IA

`main.py` tiene una **segunda cola** solo para actas (`acta_jobs`, un hilo `acta_worker`): una cada vez, porque Ollama usa todo el procesador. Llama a `http://ollama:11434/api/chat` (variables `OLLAMA_URL` y `ACTA_MODEL`, por defecto `qwen3:4b-instruct`) con las mismas instrucciones (`ACTA_SYSTEM`), el mismo esquema JSON con límites (`ACTA_SCHEMA`) y los mismos ajustes que el flujo de n8n `acta-reunion.json`. **Si se cambian en un sitio, hay que cambiarlos en el otro**, para que las dos vías den actas iguales. Si el servicio se reinicia con actas pendientes, las vuelve a poner en cola.

### Envío a Notion y por correo

El transcriptor **no** guarda el secreto de Notion ni la contraseña del correo (están en las credenciales de n8n). Para el correo llama a `http://n8n:5678/webhook/acta-correo` con el acta y el Word en base64. Para Notion, llama al *webhook* de n8n `http://n8n:5678/webhook/acta-notion` (variable `N8N_URL`) y n8n usa su credencial. Guarda solo la página elegida y el id de la tabla «Actas» en `historial/notion.json`. Los envíos van de uno en uno (`notion_lock`) para no crear la tabla dos veces. Ver [WORKFLOWS.md](WORKFLOWS.md#4-enviar-acta-a-notion).

### Cuentas

- Sin sesión, `/` muestra `entrar.html` y el resto de la API responde `401`. Lo comprueba un único *middleware* (`access_control` en `main.py`): **todo está cerrado salvo lo que aparece en `PUBLIC`**.
- La **primera** cuenta es la de **administrador**. Las siguientes quedan `pendiente` hasta que las aprueba en **Mi cuenta**; también puede desactivarlas o darles una contraseña temporal.
- Cada transcripción guarda su dueño (`usuario` en `datos.json`). Cada persona ve solo las suyas; las ajenas responden `404`. Las que no tienen dueño (anteriores a las cuentas o enviadas por n8n) las ve solo el administrador, que **no** ve las de los demás en la interfaz. Quien tenga acceso a la carpeta `shared-data` sí puede leerlo todo.
- Contraseñas con **scrypt** y sal; de las sesiones solo se guarda el hash del *token* (cookie `HttpOnly`, `SameSite=Lax`, 30 días). Tras 5 fallos, ese usuario se bloquea 1 minuto.
- La página de Notion y las direcciones de correo se recuerdan por persona, pero los envíos usan la **misma credencial de n8n** para todos.
- Contraseña del administrador olvidada: `docker compose exec whisper python auth.py <usuario>`.

### Chat y grupos

- **Chat**: una persona envía una solicitud a un nombre de usuario; nadie puede escribir hasta que la otra acepta. Tras un rechazo hay que esperar 24 h para volver a pedirlo.
- **Grupos**: un administrador invita y la persona acepta, o la persona usa el código del grupo y un administrador la acepta. Puede haber varios administradores y siempre queda al menos uno (si se va el último, pasa a serlo la persona más antigua). Al salir la última persona se borra el grupo.
- Quien entra en un grupo ve los mensajes **desde ese momento**, no los anteriores.
- Datos en SQLite (`shared-data/chat/chat.db`) y adjuntos en `shared-data/chat/archivos/`. El administrador del transcriptor no ve los chats ajenos en la web, pero **no están cifrados** en el disco.
- Solo se muestran dentro de la página imágenes, audio y vídeo de tipos conocidos (`INLINE`). El resto (HTML, SVG, PDF…) siempre se descarga, para que un archivo no pueda actuar con la sesión de quien lo abre.
- La página pregunta si hay novedades cada 2,5 s en el chat y cada 8 s en el resto. Las notas de voz necesitan `localhost` o HTTPS (lo exige el navegador).

### Llamadas

- Sección **Llamadas** (y botones de teléfono y cámara en la cabecera de cada chat): llamadas de voz y videollamadas con quien tengas un chat aceptado o un grupo en común. En grupo, hasta **6 personas** a la vez.
- Mientras tanto: silenciar el micrófono, encender o apagar la cámara (también en una llamada de voz), compartir pantalla (ordenador) y minimizar la llamada para seguir usando la app.
- Si llaman y la página está abierta suena un aviso con «Rechazar», «Contestar» y, en videollamadas, «Contestar solo con audio». Si nadie contesta en 45 s, la llamada termina. Las llamadas perdidas aparecen con un número en la pestaña.
- En un grupo, quien no contestó puede entrar después con «Unirse» mientras siga habiendo alguien dentro.
- **Cómo funciona**: el servidor (`whisper/app/llamadas.py`) solo hace de intermediario por WebSocket (`/api/llamadas/ws`) para que los navegadores se encuentren (WebRTC); el audio y el vídeo van **directamente de un navegador a otro**, cifrados (DTLS-SRTP), y no pasan por el servidor ni se graban. En grupo, cada navegador envía su imagen a cada uno de los demás, por eso el límite de 6.
- El servidor guarda solo el **historial** (quién llamó, a quién, tipo, hora, duración y estado) en la tabla `llamadas` de `shared-data/chat/chat.db`, y el texto de la transcripción en directo si se activó.
- **Transcripción en directo** (botón de subtítulos en la barra de la llamada):
  - La activa o detiene **cualquiera** de la llamada, para todos. Todos ven quién lo hizo y, mientras está activa, el aviso rojo **«Transcribiendo»** en la cabecera.
  - Cada navegador envía **solo su propio micrófono**: así se sabe quién habla sin adivinarlo, y el audio llega limpio (sin el eco de los altavoces). Con el micrófono silenciado no se envía nada; lo dicho justo antes de silenciar sí se envía.
  - En el navegador, un `AudioWorklet` pasa el micrófono a 16 kHz y se detecta cuándo se habla (por energía, con un umbral que se adapta al ruido). Cada frase sale al terminar (700 ms de silencio, o a los 20 s) por el mismo WebSocket, como audio binario (PCM de 16 bits).
  - **Idioma** (desplegable del panel, para todos; se puede cambiar en marcha): español por defecto, otros idiomas o «Detección automática» (Whisper adivina el idioma de cada frase: sirve si se mezclan idiomas, pero con frases cortas se equivoca más).
  - El servidor la pasa por Whisper (el idioma elegido, una sola pasada, el vocabulario de quien habla, la frase anterior de esa persona como contexto) y descarta lo que suele inventarse con ruido («Subtítulos por…», «Gracias por ver…»). Después reparte el texto, con nombre y minuto, a todos los de la llamada.
  - Solo se guarda el **texto** (columna `transcripcion` de la tabla `llamadas`); el audio no se graba.
  - Las frases de las llamadas van **antes** que los archivos: mientras haya frases esperando, el archivo que se esté transcribiendo se pausa entre sus fragmentos de 30 s.
  - El panel se puede ocultar solo en tu pantalla, y el texto ya transcrito se queda aunque se detenga la transcripción.
  - **Al colgar**, si hubo transcripción, aparece «Llamada con … transcrita» con **Crear el acta** (crea la transcripción en el Historial y pide su acta) y **Ver la transcripción**.
  - En **Recientes**, las llamadas transcritas tienen el botón **Abrir la transcripción**. Crea en tu Historial una transcripción sin audio, «Llamada con … fecha hora», con el nombre delante de cada frase, que se puede editar, descargar o convertir en acta. Abrirla otra vez abre la misma; si llegaron frases después, se añaden, salvo que ya la hayas editado o tenga acta. Solo la pueden abrir quienes estuvieron en la llamada o fueron llamados, y siguen en ese chat.
- **Requisitos**: el navegador solo da acceso al micrófono y la cámara en `localhost` o con **HTTPS**. Sin servidores externos, la llamada conecta entre equipos que se ven directamente (el mismo equipo o la misma red). Para llamar a través de Internet hará falta un servidor TURN (por ejemplo `coturn`), que se indica en la variable de entorno `ICE_SERVERS` del servicio `whisper`, en JSON: `[{"urls":"turn:mi-servidor:3478","username":"…","credential":"…"}]`.

### Grabar una reunión

- Tarjeta **Grabar una reunión** en *Transcribir*: graba con el micrófono del dispositivo (`MediaRecorder`, WebM/Opus, o MP4 en Safari) y, a la vez, envía cada frase a `/api/directo/ws` (mismo sistema que las llamadas, `voz.js`) para ver el texto unos segundos después.
- Ese texto es **provisional** y no se guarda. Al pulsar **Terminar y transcribir**, la grabación completa se sube como cualquier audio, con las opciones marcadas (idioma, distinguir quién habla, crear el acta al terminar), y se transcribe entera, con más precisión.
- Se puede pausar (no se graba nada ni se envía), minimizar a una barra y seguir usando la app, o descartar. Mientras se graba, la pantalla no se apaga (*Wake Lock*, si el navegador lo admite) y cerrar la página pide confirmación.
- Si se corta la conexión con el servidor, la grabación sigue (solo se pierde el texto en directo, que se reintenta cada 3 s).

### Voces (quién habla)

- Opción **Distinguir quién habla** al subir o grabar, con **cuántas personas** (o «No sé cuántas»). Después de transcribir, `voces.py` detecta los turnos de palabra (segmentación *pyannote 3.0*) y agrupa las voces por parecido (*embeddings* 3D-Speaker ERes2Net) con **sherpa-onnx**, en el procesador y sin conexión. Los modelos (~45 MB) se descargan al crear la imagen, en `/opt/voces`.
- Cada palabra de Whisper se asigna a la voz que suena en ese momento y se rehacen los fragmentos por cambio de persona (máx. 30 s). Cada fragmento lleva `hablante` («Persona 1», «Persona 2»… por orden de aparición).
- Botón **Nombres** en la transcripción: pone nombre a cada voz (con ▶ para escuchar la primera vez que habla). Se cambia en todo el texto, el `.txt`, el Word, el `.srt` y lo que lea la IA del acta.
- Coste: ~0,2 s por cada segundo de audio, además de la transcripción (fase «Distinguiendo quién habla»). Si falla, la transcripción queda sin separar, con un aviso.

### Vocabulario

- *Mi cuenta* > **Vocabulario**: hasta 100 nombres o términos (personas, clientes, productos, siglas) que se pasan a Whisper como `hotwords` en los audios de esa persona y en lo que dice en llamadas y grabaciones. Se guardan en `shared-data/cuentas/<id>-vocabulario.json`.

### Compartir

- Botón **Compartir** en una transcripción: elige un chat o un grupo en el que estés. Se envía allí un mensaje con una tarjeta que la abre.
- Quien esté **activo** en ese chat o grupo la ve en su Historial («Compartida por …») y puede leerla, escucharla, ver el acta y descargarla. No puede editarla, borrarla, compartirla, crear el acta ni enviarla a Notion o por correo (el servidor responde `403` a todo lo que no sea `GET`). Si sale del grupo, deja de verla.
- **Compartida (n)** · **Quitar** deja de compartirla en ese chat (la tarjeta queda, pero ya no abre nada).

### Preguntar a la IA

- Botón **Preguntar** en cualquier transcripción (llamadas, reuniones, audios; también en las compartidas contigo): se abre un chat en el que la IA local (la misma Qwen3 4B de las actas) responde preguntas sobre lo que se dijo, p. ej. «¿Quién dijo que se encargaba de llamar al proveedor?» → «Luis se encarga, mañana por la mañana. Lo dijo Luis [0:27]: «yo me encargo de llamar al proveedor mañana…»». El minuto es un botón que lleva a esa línea (y la reproduce si hay audio).
- La IA recibe cada línea como `Quién [minuto]: texto` (la misma forma que la cita que debe dar) y responde primero con sus palabras y después con la prueba; distingue quién lo dice de quién lo hará («Se encarga Lucía; lo dijo Helena»). Solo con lo que aparece; si no aparece, lo dice.
- Hasta ~3 000 *tokens* (~15-20 min de conversación; `PREGUNTAS_TOKENS`) se manda entera y siempre igual, así Ollama la mantiene leída: la primera respuesta tarda lo que tarda en leerla (~1-1,5 min) y las siguientes unos segundos. Más larga: se mandan solo las líneas que comparten palabras con la pregunta (las raras pesan más), con dos líneas antes y después, hasta ~1 500 *tokens*, y lo esencial del acta si la hay (~30-45 s cada pregunta).
- Se recuerdan los 6 mensajes anteriores (para «¿y cuándo lo hará?»). La conversación se guarda solo en esa pestaña del navegador (`sessionStorage`); **Borrar la conversación** la quita. **Parar** corta la respuesta.
- Una sola consulta a la IA a la vez (actas y preguntas comparten `ia_lock`): si está ocupada, la pregunta espera y se indica.

### Búsqueda

- El buscador del Historial pregunta al servidor (`/api/buscar`): mira en el nombre, el texto y el **acta**, sin tener en cuenta tildes ni mayúsculas, y con todas las palabras en cualquier orden. Muestra el trozo donde aparecen, con las palabras resaltadas, y «En el acta» si están ahí.

### Borrado automático del audio

- El audio se borra **90 días** después de subirlo (variable `AUDIO_DIAS` del servicio `whisper`; `0` = nunca). Se comprueba al arrancar y cada 6 horas. Se quedan el texto, el acta, el `.txt` y las descargas; `datos.json` guarda `audio_borrado` con la fecha.
- En la transcripción se indica la fecha en que se borrará y, después, que ya se borró.

### Actas largas y automáticas

- **Crear el acta al terminar** (casilla al subir o grabar): el acta entra en cola en cuanto la transcripción está lista.
- Si la transcripción pasa de ~32 000 *tokens* (~1 h 15 min de conversación; `ACTA_CONTEXTO_TOKENS`), se divide en partes de ~9 000 *tokens* (`ACTA_TROZO_TOKENS`), cortando entre frases; se redacta un acta de cada parte y después la IA las une en una sola (progreso «Parte 2 de 4», «Uniendo las partes»). El acta guarda `partes`. Límite: ~10 h de conversación.

### App instalable y avisos

- `manifest.webmanifest` y `sw.js` (servidos sin sesión) hacen la app **instalable** en Android, iPhone (Safari > Compartir > Añadir a pantalla de inicio) y ordenador. *Mi cuenta* > **En este dispositivo** tiene el botón **Instalar** o las instrucciones.
- El *service worker* no guarda nada en caché (ni la app ni los datos): solo muestra una página «Sin conexión» si no llega al servidor y abre la pantalla correcta al pulsar un aviso.
- **Avisos** (se activan en *Mi cuenta*): llamada entrante, mensaje nuevo (sin el texto del mensaje) y transcripción o acta lista. Solo aparecen si no estás mirando la app, y solo mientras está abierta (aunque sea en segundo plano). No se usa *web push*: pasaría por los servidores de Google, Apple o Mozilla.
- Instalar y los avisos necesitan **HTTPS** (o `localhost`), igual que las llamadas.

### Almacenamiento

```
shared-data/
├── chat/                            ← chat.db (mensajes y grupos) y archivos/ (adjuntos)
├── cuentas/                         ← usuarios.json, sesiones.json, preferencias y vocabulario de cada persona
├── historial/
│   └── 20261027-092850-62a48d/      ← id = fecha UTC + 6 caracteres aleatorios
│       ├── audio.wav                ← audio original (para el reproductor); se borra a los AUDIO_DIAS días
│       ├── datos.json               ← metadatos + frases ("acta": true si tiene acta)
│       └── acta.json                ← solo si tiene acta (botón «Crear acta» o formulario de actas de n8n)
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
 "usuario": "9f2c…",                     // id de la cuenta; null = sin dueño (solo administrador)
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
 "segmentos": [ { "inicio": 0.0, "fin": 5.0, "texto": "...", "hablante": "Ana" } ],  // hablante: solo si se separaron las voces
 "separar_voces": true, "personas": 2,   // opciones de la subida (personas null = no se sabe)
 "hablantes": ["Ana", "Persona 2"],      // en orden de aparición
 "acta_auto": true,                      // crear el acta al terminar
 "compartida": ["<id de chat o grupo>"], // dónde se ha compartido
 "audio_borrado": "2027-01-25T10:00:00Z" // solo cuando ya se borró el audio (archivo_audio pasa a null)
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
| `GET /api/estado` | `{modelo, en_cola, procesando, ratio, audio_dias, voces}` (`voces`: si se puede distinguir quién habla) |
| `GET` / `PUT /api/vocabulario` | Vocabulario propio: `{ "palabras": ["Laura Gómez", "ERP"] }` (máx. 100) |
| `GET /api/buscar?q=` | Transcripciones propias o compartidas cuyo nombre, texto o acta tienen todas las palabras (sin tildes ni mayúsculas): `{ "palabras", "resultados": [entrada + "coincide_en" (nombre/texto/acta) + "fragmento"] }` |
| `WS /api/directo/ws` | Texto en directo al grabar una reunión: frases en binario (PCM 16 kHz, 16 bits); `{ "t": "idioma", "idioma" }`; responde `{ "t": "texto", "linea": { "t", "d", "texto" } }` y `{ "t": "lenta" }` |
| `GET /manifest.webmanifest`, `GET /sw.js` | App instalable (públicos) |
| `GET` / `POST` / `DELETE /api/sesion` | Ver quién ha entrado, entrar (`{ "usuario", "clave" }`) y salir |
| `POST /api/cuentas` | Crear cuenta: `{ "nombre", "usuario", "clave" }` |
| `PUT /api/cuentas/yo/clave` | Cambiar la propia contraseña: `{ "actual", "nueva" }` |
| `GET /api/cuentas`, `PUT` / `DELETE /api/cuentas/{id}`, `POST /api/cuentas/{id}/clave` | Solo administrador: lista, aprobar o desactivar (`{ "activa": true/false }`), rechazar una pendiente, contraseña temporal |
| `GET /api/chat` | Chats, grupos e invitaciones propios, con último mensaje y `sin_leer` |
| `POST /api/chat/directo`, `/grupos`, `/unirse` | Solicitud de chat (`{ "usuario" }`), crear grupo (`{ "nombre" }`), pedir entrar (`{ "codigo" }`) |
| `POST /api/chat/{id}/aceptar`, `DELETE /api/chat/{id}` | Aceptar una solicitud o invitación; rechazarla, cancelarla o salir |
| `GET` / `POST /api/chat/{id}/mensajes` | Leer (`?despues=` o `?antes=` un id) y enviar (*multipart*: `texto`, `archivo`) |
| `GET /api/chat/{id}/archivos/{mensaje}` | Adjunto (`?descargar=true` para guardarlo) |
| `POST /api/chat/{id}/leido` | Marcar como leído hasta un mensaje: `{ "id" }` |
| `GET` / `POST /api/chat/{id}/miembros`, `PUT` / `DELETE /api/chat/{id}/miembros/{usuario}`, `PUT /api/chat/{id}` | Personas del grupo; invitar, aceptar, dar o quitar administración, expulsar y cambiar el nombre (administradores) |
| `GET /api/transcripciones` | Lista (sin frases) ordenada de más nueva a más antigua. Incluye `vista_previa`, y en las activas `progreso` (0-1), `segundos_procesando` o `posicion_cola` |
| `POST /api/transcripciones` | Subir un audio. *multipart*: `file`, `idioma` (`es`, `en`, `auto`…), opcionales `separar_voces` (`true`), `personas` (2-20; 0 = no se sabe) y `acta` (`true`: crearla al terminar). Devuelve la entrada en `en_cola` |
| `GET /api/transcripciones/{id}` | Entrada completa con `segmentos`. Incluye `mia` y, si es tuya, `compartida_en` [{`id`, `nombre`}]; si te la compartieron, `compartida_por`. Con audio, `audio_caduca` (fecha de borrado) |
| `PUT /api/transcripciones/{id}` | Editar. JSON `{ "nombre": "...", "segmentos": ["texto frase 1", "texto frase 2", ...], "hablantes": { "Persona 1": "Ana" } }` (todo opcional); mismo número de frases (se conservan los tiempos y quién habla). `400` si dos voces quedarían con el mismo nombre |
| `POST /api/transcripciones/{id}/compartir`, `DELETE …/compartir/{conv}` | Compartir en un chat o grupo (`{ "conv" }`, envía el mensaje con la tarjeta) o dejar de compartir. Solo quien la creó |
| `DELETE /api/transcripciones/{id}` | Borrar (o cancelar si está en cola). `409` si se está procesando |
| `GET /api/transcripciones/{id}/audio` | El audio (admite *Range*, para poder saltar en el reproductor) |
| `GET /api/transcripciones/{id}/exportar?formato=txt\|srt\|docx` | Descarga con el nombre de la transcripción |
| `POST /api/transcripciones/{id}/acta` | Lo usa el flujo de actas de n8n. JSON con `titulo`, `resumen_ejecutivo`, `participantes`, `bloques` [{`tema`, `resumen`}], `puntos_clave`, `decisiones`, `tareas` [{`tarea`, `responsable`, `fecha_limite`}], `segundos_ia`. Guarda `acta.json`, marca la entrada con `"acta": true` y **devuelve el mismo cuerpo** que recibe (así el flujo sigue teniendo el Markdown y el nombre del archivo) |
| `POST /api/transcripciones/{id}/acta/generar` | Botón **Crear acta**. JSON opcional `{ "participantes": "Ana, Luis", "titulo": "..." }`. Pone el acta en cola (`acta_estado`: `en_cola` → `generando` → desaparece al terminar, o `error` con `acta_error`). `409` si la transcripción no está lista o ya se está creando; `400` si no hay texto o pasa de ~10 h. Las de más de ~1 h 15 min se hacen por partes (`acta_fase` en la entrada mientras tanto) |
| `POST /api/transcripciones/{id}/preguntar` | Pregunta a la IA sobre la transcripción. JSON `{ "pregunta", "historial": [{ "rol": "usuario"\|"ia", "texto" }] }`. Responde línea a línea (`application/x-ndjson`): `{"t":"estado","texto"}` mientras espera o lee, `{"t":"texto","d"}` con cada trozo de la respuesta, `{"t":"fin","segundos","parcial"}` o `{"t":"error","texto"}`. También para quien la tiene compartida |
| `GET /api/transcripciones/{id}/acta` | El acta guardada (`404` si no tiene) |
| `GET /api/notion` | `{ "configurado": true/false, "avisar": [ids] }`: si ya se eligió la página de Notion y a quién se avisó la última vez |
| `GET /api/notion/usuarios` | `{ "personas": [{ "id", "nombre" }] }`: miembros del espacio de Notion (flujo n8n `notion-usuarios`), para el formulario **¿A quién avisamos?** |
| `POST /api/transcripciones/{id}/acta/notion` | Botón **Enviar a Notion**. JSON `{ "pagina": "<enlace de Notion>", "avisar": [{ "id", "nombre" }] }` (`pagina` solo la primera vez o para cambiarla; `avisar`: máx. 30 personas, se mencionan en la página y Notion les notifica). Llama al flujo de n8n `acta-notion` y devuelve `{ "url", "avisados" }`; guarda `notion_url`, `notion_enviado` y `notion_avisados` en `acta.json`. `400` si el enlace no es de Notion o falta; `502` con el motivo si Notion o n8n fallan |
| `GET /api/correo` | `{ "de", "para" }`: las direcciones usadas la última vez (para rellenar el formulario) |
| `POST /api/transcripciones/{id}/acta/correo` | Botón **Enviar por correo**. JSON `{ "de": "yo@gmail.com", "para": "ana@x.com, luis@x.com", "fecha": "texto" }`. Comprueba las direcciones (máx. 30), genera el Word y llama al flujo de n8n `acta-correo`. Guarda las direcciones en `historial/correo.json` y `correo_enviado` / `correo_para` en `acta.json`. `400` si alguna dirección no es válida; `502` con el motivo si falla |
| `GET /api/transcripciones/{id}/acta/exportar?formato=docx\|md` | Descarga `Acta - <nombre>.docx` o `.md`, con la transcripción completa al final |
| `POST /transcribe` | API original para n8n (ver [ARQUITECTURA.md](ARQUITECTURA.md#api-de-whisper)); ahora también guarda en el historial. Parámetro extra `origen` |

## La página (`app.js`)

Estructura del código, de arriba abajo:

| Bloque | Qué hace |
|---|---|
| `state` | Lista de transcripciones, subidas pendientes, ids subidos en esta sesión (`sessionStorage`), transcripción abierta, modo edición |
| Utilidades | `el()` crea elementos del DOM de forma segura (nunca inserta texto como HTML), iconos SVG, formatos de fecha/duración en español |
| `poll()` | Pide la lista cada 1,5 s si hay trabajos en curso y cada 10 s si no; actualiza el contador del historial, el título de la pestaña (`(42 %) Transcriptor`) y la vista actual |
| Subidas | `addFiles()` valida la extensión; `pumpUploads()` sube los archivos **de uno en uno** con `XMLHttpRequest` (para tener progreso de subida) |
| `viewTranscribe` | Zona para soltar audios, idioma y opciones (distinguir quién habla, cuántas personas, crear el acta al terminar; se recuerdan en `localStorage`), tarjeta **Grabar una reunión**, tarjeta del acta y lista "En curso y recientes" |
| `viewHistory` | Buscador (en el servidor: nombre, texto y acta, con resaltado) y lista agrupada por día (Hoy, Ayer, fecha). En cada fila, **Ver acta**, **Crear acta** o "Creando acta", y «Compartida por …» en las de otros |
| Actas en el detalle | Botón **Crear acta** (abre un formulario con participantes y título opcionales), tarjeta de progreso mientras se crea (estimado por tiempo) y error si falla. Al terminar, el botón pasa a **Ver acta**. `#/t/<id>/crear-acta` abre el detalle con el formulario ya desplegado (lo usa el botón del historial) |
| `viewActa` | Acta de reunión (`#/t/<id>/acta`): participantes, resumen, temas, puntos clave, decisiones y tabla de tareas; descargar Word / `.md` y copiar. Se llega con el botón **Ver acta** del detalle (solo aparece si la entrada tiene `acta`) |
| `viewDetail` | Cabecera con acciones (**Compartir** y **Nombres** abren su panel; solo lectura si te la compartieron), reproductor fijo arriba, frases con quién habla. Búsqueda binaria de la frase que suena; "Seguir el audio" desplaza la vista. Edición con `contenteditable` (Enter bloqueado, pegado como texto plano) |
| `route()` | Navegación por `#/transcribir`, `#/historial`, `#/t/<id>`, `#/t/<id>/acta`. Avisa si hay cambios sin guardar |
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
- Editar el acta en el navegador, como ya se hace con la transcripción.
- Buscar dentro de una transcripción abierta y resaltar coincidencias.
- Volver a separar las voces de una transcripción ya hecha (ahora se elige al subir).
