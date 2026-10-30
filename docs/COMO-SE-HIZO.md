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

## 12. Pendiente / ideas

- Actas de reuniones largas (más de ~1 h 15 min): resumir por trozos. Medir el tiempo con una reunión real de 1 hora.
- Probar el correo con una cuenta real de Gmail (contraseña de aplicación). Ya no es necesario para avisar al equipo (se hace con menciones en Notion).
- Slack y Google Docs como alternativas (opcional).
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
