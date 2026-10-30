# Flujos de n8n (workflows)

El proyecto incluye cinco flujos en `workflow/`. El instalador los importa solo; este documento sirve para **entenderlos, modificarlos o reconstruirlos a mano** en el editor de n8n (http://localhost:5678).

| Archivo | Nombre en n8n | ID | Cómo se dispara | Estado tras instalar |
|---|---|---|---|---|
| `formulario-transcribir.json` | Formulario web para transcribir audio | `Dbqa9QP06vsMRI5I` | Formulario en `/form/transcribir` | **Publicado** (activo) |
| `acta-reunion.json` | Acta de reunión (transcripción + resumen con IA) | `Acta7Rq2Lm9XwP4e` | Formulario en `/form/acta` | **Publicado** (activo) |
| `acta-notion.json` | Enviar acta a Notion | `Notion3Kx8Vb5QmZ` | *Webhook* `POST /webhook/acta-notion` (lo llama el botón **Enviar a Notion** del transcriptor) | **Publicado** (activo) |
| `acta-correo.json` | Enviar acta por correo | `Correo5Tn7Wq2HsL` | *Webhook* `POST /webhook/acta-correo` (botón **Enviar por correo**) | **Publicado** (activo) |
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

## 3. Acta de reunión (transcripción + resumen con IA)

```
Formulario ─► Transcribir ─► Preparar petición ─► Resumir con ─► Crear acta ─► Guardar en el ─► Convertir ─► Guardar ─► Mostrar
              con Whisper     a la IA (Code)       Ollama (HTTP)   (Code)        historial (HTTP)  a archivo    acta       acta
```

Usa la misma llamada a Whisper que el formulario sencillo (`origen=acta`, así aparece en el historial) y después envía el texto a **Ollama** (`http://ollama:11434/api/chat`, modelo `qwen3:4b-instruct`). Se usa un nodo HTTP y no los nodos de IA de n8n para no tener que crear credenciales: así el instalador lo deja funcionando sin pasos manuales.

| Nodo | Tipo | Qué hace |
|---|---|---|
| Formulario | `formTrigger` v2.2, ruta `acta` | Campos: *Audio* (obligatorio), *Idioma*, *Título de la reunión (opcional)*, *Participantes (opcional, separados por comas)* |
| Transcribir con Whisper | `httpRequest` v4.2 | Igual que en el formulario sencillo; *timeout* 30 min |
| Preparar petición a la IA | `code` v2 | Construye el cuerpo para Ollama: instrucciones, título/participantes si se dieron, transcripción y el **esquema JSON** del acta. Calcula `num_ctx` según la longitud del texto (≈ 3 caracteres por *token* + 4000) y da error si pasa de 32768 (~1 h 15 min de conversación) |
| Resumir con Ollama | `httpRequest` v4.2 | `POST /api/chat`, cuerpo `{{ JSON.stringify($json.peticion) }}`, *timeout* 30 min |
| Crear acta | `code` v2 | Lee el JSON de la IA y genera el acta en Markdown (con la transcripción completa al final) y un HTML para la página de resultado |
| Guardar en el historial | `httpRequest` v4.2 | `POST http://whisper:9000/api/transcripciones/{{ $json.transcripcion_id }}/acta` con todo el `$json`. Así el acta aparece en la interfaz web (botón **Ver acta**). El endpoint devuelve el mismo cuerpo, por eso los nodos siguientes siguen viendo `markdown` y `archivo` |
| Convertir a archivo | `convertToFile` v1.1 | `markdown` → archivo `<audio>-acta.md` |
| Guardar acta | `readWriteFile` v1 | `/shared/actas/<audio>-acta.md`. El nombre se lee de `$('Crear acta')`, porque tras *Convertir a archivo* `$json` ya no lo tiene |
| Mostrar acta | `form` v1, *completion* | Muestra el acta, descarga el `.md` y enlaza a `http://localhost:9000/#/t/<id>/acta` |

**Ajustes de la petición a Ollama** (y por qué):

| Ajuste | Valor | Motivo |
|---|---|---|
| `format` | Esquema JSON con `maxLength` en cada texto y `maxItems` en cada lista | Los modelos pequeños a veces **repiten la misma frase sin fin**. Ollama aplica estos límites mientras genera, así que la respuesta siempre termina. Comprobado: corta exactamente en el límite |
| `temperature` / `top_p` / `top_k` | `0.7` / `0.8` / `20` | Valores recomendados por Qwen. Con `0.2` entró en bucle en las pruebas |
| `repeat_penalty` | `1.1` | Penaliza repetir palabras |
| `num_predict` | `3000` | Último freno: un acta normal ocupa ~750 *tokens* |
| `num_ctx` | 4096–32768 | Ajustado al texto: con textos cortos usa menos RAM y va más rápido |

Ollama escribe las claves del esquema en **orden alfabético** (`bloques`, `decisiones`, …, `titulo`), no en el orden en que se definen. No afecta al resultado: *Crear acta* las coloca en su sitio.

Cambiar de modelo: `$ModeloIA` en `scripts/comun.ps1` (lo descarga el instalador) y `MODELO` en el nodo *Preparar petición a la IA*. Para descargarlo a mano: `docker compose exec ollama ollama pull <modelo>`.

---

## 4. Enviar acta a Notion

```
Recibir acta ─► Preparar página ─► ¿Ya existe la base ──sí────────────────────────────────────────────────► Crear página ─► Resultado ─► Responder al
(Webhook)       de Notion (Code)    de datos? (IF)     ──no─► Buscar tabla ─► ¿Hay una ─► ¿La encontró? ──sí──► en Notion       (Code)       transcriptor
                                                              Actas (HTTP)    tabla?      (IF) ──no─► Crear base de ─► Revisar ─► ¿Se creó? ──sí──► Crear página
                                                                                                      datos Actas      (Code)     (IF) ──no──► Responder

Pedir miembros ─► Leer miembros de Notion ─► Lista de personas ─► Responder con los miembros
(Webhook)         (HTTP)                     (Code)
```

Se usa **después de revisar el acta**: el botón **Enviar a Notion** de la vista del acta (`#/t/<id>/acta`) llama a `POST /api/transcripciones/{id}/acta/notion` del transcriptor, que envía a este flujo el acta, la transcripción, la fecha, el nombre del audio, la página elegida y (si ya existe) el id de la base de datos. El flujo crea en Notion una página dentro de la tabla **«Actas»** y devuelve su enlace; el botón pasa a **Abrir en Notion**.

| Nodo | Tipo | Qué hace |
|---|---|---|
| Recibir acta | `webhook` v2, `POST acta-notion`, responde con el nodo *Responder* | Solo accesible desde los contenedores y el propio equipo (puertos en `127.0.0.1`) |
| Preparar página de Notion | `code` v2 | Convierte el acta en bloques de Notion: aviso de IA, resumen ejecutivo, temas (`heading_3` + párrafo), puntos clave y decisiones (viñetas), **tareas como casillas** (`to_do`, con responsable y fecha en gris) y la transcripción en un **título desplegable** en trozos de 2000 caracteres (límite de Notion; máx. 100 trozos ≈ 3 h). Propiedades: *Nombre*, *Fecha*, *Participantes*, *Tareas* (número), *Audio* |
| ¿Ya existe la base de datos? | `if` v2.2 | `database_id` vacío → la busca en la página |
| Buscar tabla Actas → ¿Hay una tabla Actas? → ¿La encontró? | `httpRequest` v4.2 (`GET https://api.notion.com/v1/blocks/{página}/children`) → `code` v2 → `if` v2.2 | Si la página ya tiene una tabla llamada exactamente **«Actas»** (creada desde otro PC), usa esa; si no, la crea. Solo mira los primeros 100 bloques de la página |
| Crear base de datos Actas | `httpRequest` v4.2 | Solo la primera vez: `POST https://api.notion.com/v1/databases`, tabla *inline* «Actas» dentro de la página elegida |
| Revisar base de datos / ¿Se creó? | `code` v2 / `if` v2.2 | Si Notion dio error, salta a *Responder* con el mensaje |
| Crear página en Notion | `httpRequest` v4.2 | `POST https://api.notion.com/v1/pages` |
| Resultado | `code` v2 | `{ ok, url, database_id }` o `{ ok: false, codigo, error }` con el error explicado en español |
| Responder al transcriptor | `respondToWebhook` v1.1 | Devuelve ese JSON |
| Pedir miembros → Leer miembros de Notion → Lista de personas → Responder con los miembros | `webhook` (`POST notion-usuarios`) → `httpRequest` (`GET https://api.notion.com/v1/users`) → `code` → `respondToWebhook` | Rama aparte del mismo flujo: devuelve `{ ok, personas: [{ id, nombre }] }` (solo personas, sin integraciones; máx. 100; los invitados no salen en la API). La usa el formulario **¿A quién avisamos?** |

Detalles:

- **Aviso a los compañeros:** si el transcriptor envía `avisar: [{ id, nombre }]`, *Preparar página* pone al principio un *callout* 📣 «Nueva acta para revisar: @A, @B» con **menciones** de usuario. Notion avisa a las personas mencionadas (bandeja de entrada y, según su configuración, correo). Si la lista de miembros da `restricted_resource`, en la integración hay que activar *Capacidades → Leer la información de los usuarios*.

- Los dos nodos HTTP usan la credencial **Notion API** de n8n (*Predefined credential type*), con la cabecera `Notion-Version: 2022-06-28`, y tienen activado *Never error* + *Full response*: así los errores de Notion no rompen el flujo, sino que se explican al usuario (*integración sin acceso a la página*, *secreto incorrecto*, *sin permiso para insertar contenido*…).
- En el JSON del repositorio la credencial es `CREDENCIAL_NOTION`. `1-INSTALAR.bat` busca una credencial de tipo `notionApi` (`n8n export:credentials`) y pone su id antes de importar. Sin credencial, el flujo falla y el transcriptor pide crearla.
- El transcriptor guarda la página y el id de la base de datos en `shared-data\historial\notion.json`, y el enlace de cada acta en su `acta.json` (`notion_url`). Si la tabla «Actas» se borra en Notion, la vuelve a crear sola.
- Al enviar, el acta **sale del equipo** (va a los servidores de Notion). Por eso solo se envía al pulsar el botón.

**Conectar Notion** (una vez por equipo):

1. **Integración**: en https://www.notion.so/profile/integrations → *Nueva integración*, tipo **Interna**, nombre p. ej. `Transcriptor actas`. Copia el **secreto** (empieza por `ntn_`).
2. **Página**: crea en Notion una página (p. ej. *Actas de reuniones*) y, en `···` → **Conexiones**, añade la integración.
3. **Credencial en n8n**: en http://localhost:5678 → *Create* → **Credential** → **Notion API**, pega el secreto y guarda. El secreto solo queda en n8n (cifrado con `N8N_ENCRYPTION_KEY`).
4. Ejecuta **`1-INSTALAR.bat` otra vez**: busca la credencial y la conecta al flujo (no borra nada).
5. En el transcriptor, abre un acta → **Enviar a Notion** y pega el enlace de la página (en Notion: *Compartir → Copiar enlace*). Solo se pide la primera vez.

**Varios compañeros, una sola tabla:** cada PC tiene su propio transcriptor, pero todos pueden pegar el enlace de **la misma página** del equipo. El primero que envía un acta crea la tabla «Actas»; los demás la encuentran y escriben en ella (no se crean tablas repetidas). Basta con una integración: quien la creó puede pasar su secreto (`ntn_…`) a los compañeros por un canal privado, y cada uno lo pega en su credencial de n8n (pasos 3 a 5). Con ese secreto se puede leer y escribir en todo lo que tenga conectada la integración: conéctala solo a la página de actas. No cambies el nombre de la tabla «Actas»: se busca por ese nombre.

---

## 5. Enviar acta por correo

```
Recibir acta ─► Preparar correo ─► Enviar correo ─► Resultado ─► Responder al
(Webhook)       (Code)             (SMTP)           (Code)       transcriptor
```

Botón **Enviar por correo** de la vista del acta: se escriben los destinatarios (*Para*, separados por comas) y el remitente (*Tu correo*); se recuerdan para la próxima vez. El transcriptor (`POST /api/transcripciones/{id}/acta/correo`) genera el **Word** del acta y lo manda a este flujo junto con el acta y, si ya se envió a Notion, su enlace.

| Nodo | Tipo | Qué hace |
|---|---|---|
| Recibir acta | `webhook` v2, `POST acta-correo` | Recibe `de`, `para`, `fecha`, `notion_url`, `acta`, `archivo` y `word` (el `.docx` en base64) |
| Preparar correo | `code` v2 | Asunto `Acta: <título>` y cuerpo HTML con estilos en línea (para que se vea bien en Gmail/Outlook): participantes, botón *Abrir el acta en Notion* si lo hay, resumen ejecutivo, decisiones, tabla de tareas, temas y puntos clave. Convierte el Word en un archivo binario `acta` |
| Enviar correo | `emailSend` v2.1 | Credencial **SMTP**. Adjunta `acta` (*Attachments (File)*), sin la firma de n8n. *On error: continue*: los fallos pasan al nodo siguiente |
| Resultado | `code` v2 | Solo da por enviado el correo si el servidor lo aceptó (`accepted`). Si no, explica el error: contraseña rechazada, sin conexión, dirección no válida o falta la credencial |
| Responder al transcriptor | `respondToWebhook` v1.1 | `{ ok, aceptados }` o `{ ok: false, error }` |

En el repositorio la credencial es `CREDENCIAL_CORREO`; `1-INSTALAR.bat` pone el id de la credencial `smtp` que encuentre, igual que con Notion.

**Conectar el correo con Gmail** (una vez por equipo):

1. La cuenta de Google necesita la **verificación en dos pasos** activada.
2. Crea una **contraseña de aplicación** en https://myaccount.google.com/apppasswords (nombre p. ej. `Transcriptor`). Google muestra 16 letras: cópialas.
3. En http://localhost:5678 → *Create* → **Credential** → **SMTP**: *User* = tu Gmail, *Password* = las 16 letras (sin espacios), *Host* = `smtp.gmail.com`, *Port* = `465`, *SSL/TLS* activado. Guarda.
4. Ejecuta **`1-INSTALAR.bat` otra vez** para conectarla.
5. En un acta → **Enviar por correo**; en *Tu correo* pon el mismo Gmail.

Con Outlook u otro proveedor es igual cambiando el servidor (p. ej. `smtp.office365.com`, puerto `587`, SSL/TLS desactivado). Gmail permite unos 500 correos al día.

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
- Los flujos de Notion (`Notion3Kx8Vb5QmZ`) y de correo (`Correo5Tn7Wq2HsL`) mejor reimportarlos con `1-INSTALAR.bat`, que les pone la credencial.
- Para el flujo de actas, el ID es `Acta7Rq2Lm9XwP4e`. Tras reiniciar, espera unos segundos a que el formulario responda antes de enviar un audio: si se envía mientras n8n arranca, no se crea la ejecución.

## Ideas de ampliación

| Idea | Cómo |
|---|---|
| Actas de reuniones de más de ~1 h 15 min | Resumir por trozos: dividir la transcripción en partes, resumir cada una y combinar los resúmenes en un acta final |
| Actas más rápidas o de más calidad | Modelo más pequeño (`qwen3:1.7b`, más rápido y la mitad de RAM, redacta peor) o una API de pago (Claude, OpenAI, Gemini: rápido y céntimos por reunión, pero el texto sale del equipo) |
| Avisar por Slack | Copia de *Enviar acta por correo* cambiando el nodo de correo por uno de **Slack** (credencial de una app de Slack) con el título, el resumen y el enlace de Notion |
| Google Docs en vez de Notion | Mismo esquema con los nodos de Google Docs/Drive (credencial OAuth de Google) |
| Audios de más de 2 h | Subir el *Timeout* del nodo HTTP (p. ej. `7200000` = 2 h) |
| Subtítulos `.srt` | Llamar con `returnTimestamps=true` y convertir los fragmentos con un nodo Code |
| Automático al dejar un audio en la carpeta | Sustituir el disparador manual por *Local File Trigger* o por un *Schedule Trigger* que revise la carpeta |
| No repetir audios ya procesados | Mover cada audio a `shared-data\procesados` tras transcribirlo |
