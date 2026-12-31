# Cómo se hizo (diario del proyecto)

Registro de lo que se hizo, en orden, con los problemas encontrados y cómo se resolvieron. Sirve para replicar el proyecto desde cero o para entender por qué algo está como está.

Fecha: octubre de 2026. Equipo de pruebas: portátil de gama media con Windows, sin GPU NVIDIA.

---

## 1. Elección de la tecnología

- **Objetivo**: transcribir audios en local, gratis y sin enviar datos fuera.
- **Whisper** (OpenAI, licencia MIT) es el modelo de voz a texto de referencia y funciona sin GPU con modelos pequeños. Su implementación oficial es Python. Existen opciones en JavaScript/Node (por ejemplo `whisper.cpp` con bindings o Transformers.js), pero para un proyecto listo para usar se eligió la versión Python dentro de Docker.
- **n8n** aporta el formulario web y la automatización sin programar.
- Se buscaron proyectos en GitHub que combinaran ambos y se eligió **[sandovaledwin/whisper-n8n](https://github.com/sandovaledwin/whisper-n8n)** (commit `2108431`, julio de 2025) por ser local y gratuito: `docker-compose` con Postgres + n8n + una API FastAPI de Whisper.

## 2. Preparar el equipo

1. Se comprobó Git, WSL2 y Docker. Docker no estaba.
2. Instalación: `winget install --id Docker.DockerDesktop -e`.
3. Problema: la terminal abierta no reconocía `docker`. **Causa**: el PATH no se actualiza en ventanas ya abiertas. **Solución**: recargar el PATH (`Machine` + `User`) o abrir otra ventana. Esto quedó en `Actualizar-Path` de `comun.ps1`.
4. Al abrir Docker Desktop: aceptar condiciones; la cuenta es opcional (*Skip*).

## 3. Revisión del repositorio original

Antes de arrancar se revisó el código. Hallazgos:

| Hallazgo | Riesgo | Corrección |
|---|---|---|
| `.env` con contraseñas de ejemplo públicas | Cualquiera conoce las claves de la base de datos y del cifrado de n8n | Claves aleatorias de 64 hex por instalación |
| Puertos `5678:5678` y `9000:9000` | Accesibles desde toda la red local (p. ej. Wi-Fi pública) | `127.0.0.1:5678:5678` y `127.0.0.1:9000:9000` |
| Endpoint `POST /ffmpeg` con `subprocess.run(..., shell=True)` | Ejecución de comandos arbitrarios: el filtro `startswith("ffmpeg ")` se salta con `ffmpeg ; otro-comando` | Endpoint desactivado (y eliminado del todo al reescribir `main.py`, sección 9) |
| `n8nio/n8n:latest` | Cada instalación puede recibir una versión distinta | Fijado a `2.44.6` en el paquete |
| `Dockerfile` en la raíz | No lo usa el `docker-compose.yml` (usa la imagen oficial) | Excluido del paquete |

## 4. Primer arranque: errores de construcción

| # | Error | Causa | Solución |
|---|---|---|---|
| 1 | `failed to execute bake: exit status 1` | El nuevo sistema de construcción *bake* de Docker Compose falla con este proyecto | `$env:COMPOSE_BAKE = "false"` antes de `docker compose up --build` (con Compose v5 dejó de bastar: ver sección 9) |
| 2 | La construcción descargaba varios GB | `pip install openai-whisper` instala PyTorch con CUDA (NVIDIA) | Instalar antes `torch` desde `https://download.pytorch.org/whl/cpu` |
| 3 | Fallo de pip con `typing_extensions` / `flit_core` | El pip de `python:3.10-slim` era demasiado antiguo para el índice de PyTorch | `pip install --upgrade pip` primero |
| 4 | La API no arrancaba: `Query() got an unexpected keyword argument 'enum'` | FastAPI eliminó el argumento `enum=` | `transcriptType: Literal["segment", "word"] = Query("segment")` |

Con esto los tres contenedores quedaron en marcha y `http://localhost:9000/docs` respondía.

## 5. Flujo por carpeta

1. Se creó la cuenta de propietario en http://localhost:5678 (local).
2. Se construyó el flujo *Transcribir audios con Whisper*: Manual → Leer audios → HTTP a Whisper → Convertir a texto → Guardar.
3. Acceso a archivos: desde n8n 2.0 los nodos de archivos solo pueden usar `~/.n8n-files`, así que no podrían leer `/shared`. **Solución**: `N8N_RESTRICT_FILE_ACCESS_TO=/shared` en `docker-compose.yml` y reiniciar n8n.
4. Problema al lanzar comandos `n8n` dentro del contenedor (`execute`, `publish`…): "port 5679 in use". **Causa**: el n8n en marcha ya usa ese puerto para sus *task runners*. **Solución**: `-e N8N_RUNNERS_BROKER_PORT=5690` en cada `docker compose exec`.
5. Al importar por terminal, n8n no veía los cambios hasta **reiniciarlo**.

## 6. Formulario web

Objetivo: que una persona sin conocimientos suba un audio desde el navegador y obtenga el texto.

1. Flujo *Formulario web para transcribir audio* con Form Trigger → HTTP → Convertir → Guardar → Form Ending.
2. Problema: `/form/transcribir` daba **404**. **Causa**: en Form Trigger v2.2 la ruta personalizada se lee de `options.path`; el formulario se había registrado con el `webhookId`. **Solución**: poner `transcribir` en *Options → Path* y reimportar con el mismo ID.
3. Problema: el nodo HTTP no encontraba el binario `data`. **Causa**: el archivo subido se guarda con la etiqueta del campo como clave (`Audio`). **Solución**: `Object.keys($binary)[0]`.
4. Mejora pedida: descargar el texto al terminar. **Solución**: Form Ending con *Return Binary File* (`returnBinary`) sobre el binario `data` del nodo Convertir. Muestra el texto **y** descarga el `.txt`.

## 7. Problema de idioma

- Prueba: canción en español de 2 min 45 s. Resultado: texto **en inglés**, aparentemente a medias, con una frase repetida inventada.
- **Causa**: Whisper detecta el idioma escuchando **solo los primeros 30 s**; con música o silencio al principio se equivoca, y al forzar el idioma erróneo "traduce" e inventa texto (alucinación). La duración no era el problema: Whisper no tiene límite de duración (trocea el audio internamente).
- Opciones valoradas: forzar el idioma, o usar un modelo mayor (`small`). Como el uso real será voz hablada (reuniones) y no música, se decidió **forzar español por defecto** y **mantener `base`** por velocidad.
- Cambios:
  - `main.py`: parámetro `language` (por defecto `es`; `auto` → detección) y campo `language` en la respuesta.
  - Formulario: desplegable opcional *Idioma del audio* (Español / Inglés / Detección automática).
- Resultado: la misma canción se transcribió en español en **36 s**.

## 8. Empaquetado para el grupo

Requisito: compañeros sin conocimientos de programación y sin VS Code, en sus portátiles.

Decisiones:

| Decisión | Motivo |
|---|---|
| ZIP con `.bat` de doble clic numerados (1-4) | No hace falta abrir terminal ni saber comandos |
| Lógica en PowerShell (`scripts\`) | Viene con Windows; no hay que instalar nada |
| El instalador ofrece instalar Docker con winget | Es el único requisito previo |
| `.env` generado en cada equipo; no incluido en el ZIP | Cada instalación tiene claves propias |
| `name: transcriptor` en `docker-compose.yml` | Nombres de contenedores y volúmenes fijos aunque cambie el nombre de la carpeta (los scripts dependen de ellos) |
| Versiones fijadas (n8n 2.44.6, torch 2.14.1, FastAPI 0.159.1, Uvicorn 0.54.0, commit de Whisper) | Todos instalan exactamente lo probado |
| IDs fijos en los JSON de los flujos | Reimportar sustituye en vez de duplicar; el instalador sabe qué publicar |
| Importar y publicar flujos por terminal + reiniciar n8n | El formulario queda activo sin que el usuario cree cuenta ni toque n8n |
| Recomendar `C:\Transcriptor` y avisar de OneDrive/tildes | Docker Desktop da problemas montando esas rutas |
| `.ps1` en UTF-8 con BOM, `.bat` en ASCII | PowerShell 5.1 rompe las tildes sin BOM; `cmd` no gestiona bien UTF-8 |
| ZIP sin carpeta intermedia | El primer ZIP tenía una carpeta extra y no coincidía con la guía ("extrae en C:\Transcriptor") |

Problema durante el desarrollo de los scripts: en PowerShell 5.1 las comillas dentro de argumentos para `sh -c` o `psql` se rompen. Se evitó copiando scripts/archivos al contenedor en vez de pasarlos como texto en la línea de comandos.

### Prueba de instalación limpia
Se extrajo el ZIP en una carpeta de prueba (con la instalación de desarrollo parada) y se verificó: instalación completa sin cuenta de n8n, formulario funcionando, `2-INICIAR`, `3-PARAR` y `4-DESINSTALAR`. Después se borró la carpeta de prueba.

**No probado**: instalación en un equipo **sin** Docker previo (la rama winget + reinicio), Windows 10, y equipos con 8 GB de RAM.

## 9. Interfaz web propia

Petición del grupo: una interfaz mejor que el formulario de n8n, con historial de transcripciones y fechas.

**Por qué una página propia:** el formulario de n8n solo admite campos simples (archivo, desplegable, texto); no puede mostrar listas, pestañas, progreso ni un reproductor. Se decidió:

| Decisión | Motivo |
|---|---|
| Servir la interfaz desde el contenedor de Whisper (FastAPI + archivos estáticos) | Ya existía; no añade contenedores, puertos ni instalación |
| JavaScript puro, sin frameworks ni CDN | Funciona sin Internet y no hay nada que compilar |
| Cola en el servidor (un hilo de trabajo) | Se pueden subir varios audios y cerrar la página; Whisper procesa mejor de uno en uno |
| El endpoint `/transcribe` de n8n usa la misma cola y guarda en el historial | Todo lo transcrito, venga de donde venga, aparece en un solo sitio |
| Guardar las frases con sus tiempos | Permite el reproductor sincronizado, editar sin perder los tiempos y exportar subtítulos |
| Mantener el formulario de n8n como alternativa, con el mismo estilo y un enlace a la interfaz | No se pierde nada de lo que ya funcionaba |

Funciones: subida múltiple con arrastrar y soltar, cola con progreso real y tiempo restante, historial con fechas y buscador, reproductor que salta a cada frase y resalta la que suena, edición de frases y título, exportación a `.txt`, `.docx` y `.srt`, copiar, borrar, modo oscuro y diseño para móvil. Detalle técnico en [INTERFAZ.md](INTERFAZ.md).

Problemas encontrados:

| Problema | Causa | Solución |
|---|---|---|
| El progreso se quedaba siempre en 0 % | Para leer el avance se sustituye `tqdm` en el módulo `whisper.transcribe`, pero ese nombre también es una **función**: `import whisper.transcribe as m` devolvía la función | Tomar el módulo de `sys.modules["whisper.transcribe"]` |
| El formulario de n8n fallaba con `EACCES: permission denied` al guardar el `.txt` | Whisper (usuario `root`) había creado antes un `.txt` con el mismo nombre y n8n (usuario `node`) no podía sobrescribirlo | `os.umask(0)` en Whisper y corregir permisos de los `.txt` existentes al arrancar |
| `failed to execute bake: exit status 1` otra vez, aunque se ponía `COMPOSE_BAKE=false` | Docker Desktop se actualizó a Compose **v5**, que construye siempre con *bake* e ignora esa variable | El instalador construye con `docker build -t transcriptor-whisper .\whisper` y luego `docker compose up -d`; `image: transcriptor-whisper` en el `docker-compose.yml` |

Pruebas realizadas (27/10/2026), sobre una instalación limpia hecha con `1-INSTALAR.bat`:
- API: subir dos audios a la vez (cola y posición), progreso real (0 → 27 → 55 → 80 % → lista), editar, exportar los tres formatos, salto en el audio (respuesta `206 Partial Content`), borrar (borra también el `.txt`), reinicio del servicio a mitad de una transcripción (se reanuda sola).
- n8n: formulario (aparece en el historial como "Formulario n8n", sin atribución, con el nuevo estilo) y flujo por carpeta ("Carpeta").
- Navegador (Chrome controlado con puppeteer): arrastrar un audio, esperar a "Lista", abrir, pulsar la frase 9 (el audio salta a 1:03 y la frase se resalta), editar y guardar, menú de descarga, buscador, subida de tres archivos con uno no válido (se rechaza con aviso).
- Capturas en modo claro, oscuro y a 390 px de ancho (móvil).

## 10. Actas de reunión con IA (Fase 2)

Objetivo del planteamiento: pasar la transcripción a un modelo de IA (OpenAI / Qwen) que detecte los puntos clave, organice la conversación por bloques y genere un resumen ejecutivo y la lista de tareas con responsables.

Decisión: **Ollama local con `qwen3:4b-instruct`**, para mantener la idea del proyecto (gratis y sin que nada salga del equipo). Se añadió como cuarto contenedor y como un flujo nuevo de n8n (formulario `/form/acta`), sin tocar los que ya funcionaban.

| Problema | Causa | Solución |
|---|---|---|
| La primera acta no terminaba nunca (20 min al 400 % de CPU para una reunión de 2 min) | El modelo entró en **bucle**: repetía la misma frase sin parar dentro de un apartado. Influía `temperature: 0.2` (demasiado baja para Qwen) | Muestreo recomendado por Qwen (`0.7` / `top_p 0.8` / `top_k 20`), `repeat_penalty 1.1` y, sobre todo, **`maxLength` / `maxItems` en el esquema JSON**: Ollama los aplica mientras genera, así que la respuesta siempre termina. `num_predict: 3000` como último freno |
| Con esquema JSON, la IA escribía los apartados en orden alfabético (`bloques` antes que `titulo`) | Ollama ordena las propiedades del esquema | Se acepta: no afecta al resultado (el nodo *Crear acta* las ordena). Se probó a quitar el esquema y pedir la forma en el texto: funcionaba, pero sin límites duros no se puede garantizar que no haya bucles |
| Tras reimportar y publicar el flujo, la siguiente ejecución usó la versión **antigua** | n8n conservaba en memoria la versión anterior | Reiniciar n8n después de publicar y comprobar en Postgres que `activeVersionId` apunta a la versión nueva |
| El acta se generaba pero fallaba al guardarla: `the given path is a directory` | En *Guardar acta* se usaba `$json.archivo`, pero tras *Convertir a archivo* `$json` ya no tiene ese campo y la ruta quedaba en `/shared/actas/` | Leer el nombre de `$('Crear acta').item.json.archivo` |
| Un envío al formulario no creó ninguna ejecución | Se envió mientras n8n terminaba de arrancar | Esperar unos segundos tras el reinicio |
| `docker compose exec … --input=/tmp/…` desde Git Bash fallaba con `ENOENT C:/Users/…/Temp/…` | Git Bash convierte las rutas `/tmp/…` en rutas de Windows | Ejecutar esos comandos desde PowerShell (como hace el instalador) |
| El sistema se quedó con 0,5 GB de RAM libre durante las pruebas | Docker (WSL) ocupa ~7,3 GB: IA 3,3 GB + Whisper 0,6 GB + n8n/Postgres 0,5 GB + la propia máquina virtual | Documentado como requisito: 16 GB de RAM para las actas; cerrar otros programas pesados |

Pruebas realizadas (27/10/2026): reunión de prueba de 2 minutos (generada con la voz de Windows, 4 personas, 3 temas, cifras, 2 decisiones y 4 tareas), enviada **3 veces** por el formulario: 3 de 3 correctas, entre 3 min 10 s y 4 min. Whisper la transcribió casi sin errores. Las 3 actas recogieron bien el resumen, los temas, las cifras y las decisiones. Responsables: sin participantes en el formulario falló 1 de 4 en cada prueba (la IA no sabe quién dice «yo me encargo»); con título y participantes, 4 de 4.

## 11. Enviar el acta a Notion (Fase 3)

Objetivo del planteamiento: guardar el acta en Google Docs o Notion y avisar por Slack o correo.

Decisiones:

- **Notion** primero. El envío es **manual, con un botón, después de revisar el acta**: la IA puede equivocarse (sobre todo con los responsables) y, al enviarla, el acta sale del equipo.
- El envío lo hace **n8n** (flujo `acta-notion.json` con *webhook*), no el transcriptor: el secreto de Notion queda solo en la credencial de n8n, cifrada, y nunca pasa por el chat ni por los archivos del proyecto.
- Las actas van a una **tabla «Actas»** que el flujo crea la primera vez dentro de la página elegida (fecha, participantes, nº de tareas), y las tareas son **casillas** para marcarlas en Notion.
- La credencial se conecta sola: `1-INSTALAR.bat` busca una credencial `notionApi` y pone su id en el flujo al importarlo.

| Problema | Causa | Solución |
|---|---|---|
| n8n pedía crear la cuenta de propietario al entrar en el panel | El instalador nunca crea la cuenta (los formularios funcionan sin ella) | Crearla al abrir http://localhost:5678; es local, no una cuenta de internet |
| El id de la credencial es distinto en cada equipo | n8n genera ids al crear credenciales | `CREDENCIAL_NOTION` en el JSON y sustitución en el instalador |
| La credencial de Notion de n8n manda por defecto `Notion-Version: 2022-02-22` | Valor fijo de n8n cuando no se indica | Cabecera `Notion-Version: 2022-06-28` en los nodos HTTP |

**Aviso por correo**: segundo botón, **Enviar por correo** (flujo `acta-correo.json`, nodo *Send Email* con credencial SMTP). Independiente de Notion: el correo lleva el resumen, las decisiones y las tareas en el cuerpo y el acta completa en Word adjunta; si el acta ya está en Notion, incluye el enlace. Se eligió correo y no Slack porque todo el mundo tiene correo y con Gmail basta una contraseña de aplicación.

| Problema (correo) | Causa | Solución |
|---|---|---|
| Sin credencial de correo, el transcriptor decía «enviado» | Con *On error: continue*, si falta la credencial n8n pasa el elemento de entrada tal cual, sin campo `error` | *Resultado* solo da por bueno el envío si el servidor devolvió `accepted` |

Prueba del correo (28/10/2026) con un servidor de correo de pruebas local (Mailpit, borrado después): llegó a los 2 destinatarios con asunto, HTML correcto y el Word adjunto (38 KB, se abre bien). Mensajes comprobados: dirección no válida y falta de credencial.

Pruebas de Notion (28/10/2026): 3 actas enviadas (una de 7 min 39 s); la primera creó la tabla y la página en ~3 s, las siguientes ~1 s. Comprobados los mensajes de error: enlace que no es de Notion y página sin la integración conectada (no se pierde la página ya configurada).

**Aviso al equipo con menciones en Notion (30/10/2026).** El correo con Gmail se quedó atascado: con una cuenta de Google Workspace no se puede crear contraseña de aplicación (SMTP daba `535 BadCredentials`). Se valoró guardar las actas en una carpeta compartida de Google Drive, pero Drive no avisa cuando alguien añade un archivo y habría que configurar un proyecto de Google Cloud. Como el equipo ya trabaja en Notion, el aviso se hace **dentro de Notion**:

- Al pulsar **Enviar a Notion** sale **«¿A quién avisamos?»** con los miembros del espacio (rama `notion-usuarios` del flujo, `GET /v1/users`). Las personas marcadas se **mencionan** en un recuadro 📣 al principio de la página y Notion les notifica. Se recuerdan para la próxima vez.
- Sigue habiendo revisión antes de avisar (el aviso sale con el mismo botón que guarda el acta), y no hace falta configurar correo.
- **Varios PCs, una tabla**: cada compañero tiene su propio transcriptor, que solo recordaba *su* tabla. Si todos usaban la misma página, cada uno habría creado otra tabla «Actas». Ahora, antes de crearla, el flujo busca en la página una tabla llamada «Actas» y la reutiliza.

| Problema | Causa | Solución |
|---|---|---|
| La lista de miembros solo devolvía al dueño | La API de Notion no lista a los **invitados**, solo a los miembros del espacio | Documentado: los compañeros deben ser miembros del espacio |
| Justo tras reiniciar n8n, el transcriptor decía «el flujo no está activo» | Los *webhooks* tardan unos segundos en registrarse | Esperar y reintentar; comprobado `activeVersionId` en Postgres |

Pruebas (30/10/2026): la mención llega a la bandeja de entrada de Notion; sin `database_id` guardado, el acta entró en la tabla «Actas» existente (no se creó otra) y el transcriptor recuperó su id.

## 12. Transcripción más rápida con faster-whisper

Se decidió **mantener la privacidad** (nada de servicios de IA en la nube como Groq o Gemini) y acelerar la transcripción en local cambiando openai-whisper por **faster-whisper** (mismos modelos, CTranslate2, pesos de 8 bits).

Medido con un audio de reunión de 3 min 24 s en el portátil del proyecto (Intel Core i5-8265U, 4 núcleos / 8 hilos):

| Configuración | Tiempo |
|---|---|
| openai-whisper `base` (antes) | 36,8 s |
| faster-whisper `base`, 8 hilos, búsqueda `beam=5` (valores por defecto) | 104,7 s |
| faster-whisper `base`, 8 hilos, `beam=1` | 33,7 s |
| **faster-whisper `base`, 4 hilos, `beam=1`** (elegida) | **14,3 s** (13,5 s en la prueba final) |
| faster-whisper `base`, 4 hilos, `beam=5` | 29,1 s |
| faster-whisper `small`, 4 hilos, `beam=1` | 42,7 s |
| `float32` en lugar de `int8` (4 hilos) | 42,8 s |

| Problema | Causa | Solución |
|---|---|---|
| Con los valores por defecto era **más lento** que antes | faster-whisper busca 5 alternativas (`beam_size=5`) y openai-whisper solo una; además, usar los 8 hilos (4 son virtuales) ralentiza mucho los cálculos de 8 bits | `beam_size=1` y un hilo por núcleo real (`physical_cores()`, leyendo `/proc/cpuinfo`) |

El texto apenas cambia (diferencias como «aprobar» → «a probar»). El filtro de silencios no empeora el resultado y ahorra tiempo en reuniones con pausas. La imagen bajó de 4,9 GB a 0,9 GB al no necesitar PyTorch.

## 13. Transcripción en directo de las llamadas

Se descartaron el reconocimiento de voz del navegador (en Chrome envía el audio a Google) y ejecutar Whisper dentro del navegador (lento en móviles y portátiles modestos). Cada navegador corta **su propio micrófono** en frases y las envía al servidor, que las transcribe con el mismo faster-whisper y reparte el texto con el nombre de quien habla. Así no hace falta distinguir voces, y el audio llega sin eco.

Probado con tres navegadores (dos con un audio de voz como micrófono y un tercero ajeno a la llamada), en el mismo portátil de 4 núcleos:

| Situación | Retraso desde el final de la frase |
|---|---|
| Solo la llamada | 1 a 3 s |
| Llamada mientras se transcribe un audio de 3 min 24 s (con prioridad para la llamada) | 3 a 8 s |
| Lo mismo, sin prioridad | 20 a 40 s |

Problemas encontrados:

| Problema | Solución |
|---|---|
| Algunas frases tardaban 20 s en transcribirse | Con poca confianza, Whisper repite la frase hasta 5 veces con otros ajustes. En directo se hace una sola pasada (`temperature=0`), con tope de tokens según la duración, y se descarta lo dudoso |
| Faltaban mayúsculas y puntos en la primera frase de cada persona | Antes de su primera frase, Whisper recibe como contexto una frase de ejemplo con puntuación; después, la frase anterior de esa persona |
| Se perdía el principio de la primera palabra («Necesito» → «Un sitio») | Se envían también los 500 ms anteriores a detectar la voz |
| Con `num_workers=2` (para que las frases no esperaran al archivo), todo iba el doble de lento (46 s frente a 19–22 s) | Un solo worker; el archivo se pausa entre fragmentos mientras hay frases esperando |
| El contenedor está en hora UTC y el nombre «Llamada con … 13.51» salía con una hora menos | El navegador envía su zona horaria al abrir la transcripción |

## 14. Mejoras para sacar más partido: voces, grabación, compartir, app instalable

Objetivo: aprovechar mejor lo que ya hace la app, sin servicios externos. HTTPS y el acceso desde fuera los prepara otra persona; la app ya funciona con ellos (avisos, instalación y micrófono lo necesitan).

| Mejora | Cómo |
|---|---|
| Distinguir quién habla | `voces.py` con **sherpa-onnx** (segmentación pyannote 3.0 + *embeddings* 3D-Speaker). Las palabras de Whisper se asignan a la voz que suena en ese momento. Botón **Nombres** para ponerles nombre |
| Grabar una reunión | `grabar.js` (`MediaRecorder`) + `directo.py` (WebSocket con el mismo sistema que las llamadas, ahora en `voz.js`). Al terminar se sube la grabación completa |
| Acta al terminar / al colgar | Casilla al subir o grabar (`acta_auto`), y aviso «Llamada transcrita» con **Crear el acta** |
| Actas largas | Por partes de ~9 000 *tokens*, cortando entre frases, y una consulta final que las une |
| Vocabulario | Lista por persona, pasada como `hotwords` a faster-whisper (audios, llamadas y grabaciones) |
| Búsqueda | `/api/buscar`: nombre, texto y acta; sin tildes ni mayúsculas; todas las palabras en cualquier orden |
| Compartir | Lista `compartida` (ids de chat o grupo) en `datos.json`; acceso de solo lectura mientras se sea miembro activo |
| Idioma en las llamadas | Desplegable en el panel, para todos y cambiable en marcha; también «Detección automática» |
| Borrado del audio | Hilo que cada 6 h borra los audios de más de `AUDIO_DIAS` (90) días |
| App instalable y avisos | `manifest.webmanifest`, `sw.js` sin caché, iconos generados con Edge sin interfaz; avisos con `showNotification` desde el propio dispositivo (sin *web push*) |

**Elección del separador de voces.** Se probaron dos modelos de voz con sherpa-onnx sobre una conversación de dos voces sintéticas y una grabación real de 4 personas: 3D-Speaker ERes2Net acertó el 77 % de los fragmentos con voz (WeSpeaker, el 62 %) y separó bien las 4 voces reales. pyannote con PyTorch se descartó porque volvería a hacer la imagen de unos 5 GB.

**Medido** (portátil sin GPU):

| Prueba | Resultado |
|---|---|
| Audio de 42 s con dos personas, separando voces | 19 s en total; 5 de 5 fragmentos con la persona correcta |
| Grabación de reunión en el navegador | Primer texto en directo a los 13-16 s de empezar (la primera frase es larga); duración del archivo final igual a la grabada |
| Imagen de Whisper | de 0,89 a 1,05 GB (sherpa-onnx + modelos) |
| Acta por partes (forzada con partes pequeñas: 2 partes + unión) | 12 min de IA (~4 min por consulta, casi todo en escribir la respuesta). Una reunión real de 2 h serían unas 3 partes + unión: ~15-20 min |

**Problemas encontrados:**

| Problema | Solución |
|---|---|
| Al leer `datos.json` justo mientras se reemplazaba, a veces no existía (carpeta compartida con Windows) | `load_entry` reintenta unas veces antes de responder 404 |
| La clase `recording` del cuerpo de la página ya la usaba el botón del micrófono del chat (fondo rojo) | La grabación usa `rec-on` |
| El panel «En este dispositivo» se pintaba antes de estar en la página y quedaba vacío | Se pinta al crearlo, sin esperar a que esté en la página |
| Con un texto que cabe en una sola parte, el acta por partes hacía una «unión» innecesaria | Por partes solo si salen dos o más |
| La búsqueda no encontraba nada dentro de las actas: `datos.json` solo dice si hay acta, el contenido está en `acta.json` | La búsqueda lee `acta.json` |
| La prueba con Ollama y dos Whisper a la vez se quedó sin memoria (16 GB) | Probar el acta con un solo contenedor de pruebas y la IA, sin navegadores abiertos |

**Preguntar a la IA sobre una transcripción.** Botón **Preguntar**: chat con la IA local sobre lo que se dijo, respuesta escrita según sale (*streaming* de Ollama reenviado línea a línea). Cada línea lleva `[minuto] Quién: texto`, y la IA responde con el nombre, la frase entre comillas y el minuto, que en la página es un botón que lleva a esa línea.

| Decisión | Por qué |
|---|---|
| Transcripción entera (hasta ~3 000 *tokens*) siempre con el mismo principio y `num_ctx` fijo (8 192) | Ollama reutiliza lo ya leído: la primera respuesta ~1-1,5 min, las siguientes 3-11 s. Un tamaño de contexto distinto recargaría el modelo |
| Más larga: fragmentos por palabras de la pregunta (raíz de 5 letras, sin tildes; las palabras raras pesan más) ± 2 líneas, hasta ~1 500 *tokens* | En CPU la IA lee ~10-15 *tokens*/s: una hora entera tardaría ~15 min por pregunta. Así, ~30-45 s |
| Un candado (`ia_lock`) para actas y preguntas | Dos consultas a la vez no caben bien en 16 GB y van las dos más lentas |
| Conversación solo en la pestaña del navegador | No se guarda nada nuevo en el servidor |
| Líneas como `Ana [1:05]: texto` y un ejemplo de respuesta en las instrucciones | Con `[1:05] Ana: texto` el modelo de 4B se equivocaba de persona en frases como «Lucía se encarga… y yo preparo…» y añadía notas; así acierta y responde en una frase + la cita |

| Prueba (portátil sin GPU) | Resultado |
|---|---|
| Llamada corta, «¿Quién dijo que se encargaba de llamar al proveedor?» | «Luis… Lo dijo Luis [0:27]: «yo me encargo de llamar al proveedor mañana por la mañana…»» en 42 s (86 s con el modelo sin cargar) |
| Pregunta de seguimiento («¿Y cuándo lo va a hacer?») | 14 s, responde «mañana por la mañana» |
| Algo que no se dijo («¿Cuánto cuesta el presupuesto?») | «No aparece en la transcripción», 5 s |
| Llamada larga (~5 400 *tokens*, la frase en el minuto 10) | Encuentra la línea correcta («el lunes») en 41 s |
| Audio real con dos voces separadas: «Lucia se encarga de llamar al proveedor», dicho por Helena | «Lucia se encargaba… Lo dijo Helena [0:23]»; también acierta quién manda el informe y cuándo, y quién prepara la presentación |

## 15. Pendiente / ideas

- Probar **Preguntar** con llamadas reales largas y preguntas con otras palabras («¿quién iba a contactar con el suministrador?»): la búsqueda de fragmentos es por palabras, no por significado.
- Medir el acta por partes con una reunión real de más de 1 h 15 min.
- Probar la separación de voces con reuniones reales (sala con eco, gente que se pisa).
- Probar el correo con una cuenta real de Gmail (contraseña de aplicación). Ya no es necesario para avisar al equipo (se hace con menciones en Notion).
- Slack y Google Docs como alternativas (opcional).
- Medir faster-whisper con una reunión real (voces naturales, ruido) y comparar `base` con `small`.
- Probar la transcripción en directo con personas reales en dispositivos distintos (con HTTPS), y valorar el modelo `small` solo para las llamadas.
- Subir el *timeout* de 30 min de los flujos de n8n para reuniones de más de 2 h (la interfaz web no tiene ese límite).
- Confirmar la licencia del repositorio original (su README dice MIT, pero no tiene archivo `LICENSE`).

---

## Replicar desde cero (resumen)

Si alguien quiere rehacerlo partiendo del repositorio original en vez de usar este paquete:

```powershell
winget install --id Docker.DockerDesktop -e          # reiniciar y abrir Docker Desktop
git clone https://github.com/sandovaledwin/whisper-n8n.git
cd whisper-n8n
```

1. Aplicar los cambios de las secciones 3, 4, 5 (variable `N8N_RESTRICT_FILE_ACCESS_TO`) y 7 a `docker-compose.yml`, `whisper/Dockerfile` y `whisper/app/main.py`. La versión final de cada archivo está en este paquete: basta con copiarlos.
2. Generar `.env` con claves aleatorias (ver `scripts\instalar.ps1`, paso 2).
3. `docker build -t transcriptor-whisper .\whisper` y después `docker compose up -d`
4. Importar y publicar los flujos de `workflow/` ([WORKFLOWS.md](WORKFLOWS.md#modificar-un-flujo-con-seguridad)) o reconstruirlos a mano siguiendo ese documento.

O, más sencillo: usar este paquete directamente con `1-INSTALAR.bat`.
