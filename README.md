# Transcriptor de audio local (Whisper + n8n + Ollama)

Convierte audios (reuniones, clases, entrevistas, notas de voz…) en texto **en tu propio portátil**: gratis, sin cuentas en la nube y sin que el audio salga del equipo.

Se usa desde una página web local (`http://localhost:9000`):

- **Transcribir**: arrastra uno o varios audios; se transcriben en cola, uno tras otro, con barra de progreso y tiempo restante.
- **Historial**: todas las transcripciones con fecha, duración e idioma, y buscador por nombre o por el texto.
- **Reproductor sincronizado**: al pulsar una frase, el audio salta a ese momento y la frase que suena se resalta.
- **Editar** el texto y el título en el navegador; **descargar** en `.txt`, Word (`.docx`) o subtítulos (`.srt`).
- Modo claro y oscuro; funciona también en pantallas pequeñas.

**Actas de reunión con IA** (`http://localhost:5678/form/acta`): sube el audio de una reunión y, además de transcribirlo, una IA local (**Qwen3 4B** en **Ollama**) redacta el acta: resumen ejecutivo, temas tratados, puntos clave, decisiones y tareas con responsable y fecha límite. También se puede crear el acta de **cualquier audio ya transcrito** con el botón **Crear acta** (en la transcripción o en el Historial). El acta queda junto a su transcripción: el botón **Ver acta** la muestra y permite descargarla en **Word** o `.md`. También se guarda en `shared-data\actas`. Tampoco sale nada del equipo.

**Enviar a Notion** (opcional): una vez revisada, el acta se envía con un botón a una tabla **«Actas»** de Notion, con las tareas como casillas y la transcripción en un desplegable. Al enviarla eliges **a qué compañeros avisar**: se les menciona (@nombre) al principio del acta y Notion les envía una notificación. Si cada compañero conecta su transcriptor a la **misma página**, todas las actas del equipo van a la misma tabla. Lo hace n8n con tu credencial de Notion; solo en este caso el acta sale del equipo. Cómo conectarlo: [WORKFLOWS.md](docs/WORKFLOWS.md#4-enviar-acta-a-notion) o `LEEME PRIMERO.txt`.

**Enviar por correo** (opcional): otro botón manda el acta a quien indiques, con el resumen y las tareas en el cuerpo del correo y el acta completa en Word adjunta (y el enlace de Notion si ya se envió). Lo envía n8n con tu cuenta de correo (p. ej. Gmail con una contraseña de aplicación): [WORKFLOWS.md](docs/WORKFLOWS.md#5-enviar-acta-por-correo).

Se mantiene además el **formulario sencillo de n8n** (`http://localhost:5678/form/transcribir`), de un audio cada vez, y un flujo que transcribe una **carpeta** de audios. Todo lo que transcriben aparece también en el historial.

```
Navegador ──► Interfaz web + API (FastAPI) ──► cola ──► Whisper (IA de voz a texto) ──► historial + .txt
                    ▲
n8n (formulario / carpeta) ─── POST /transcribe ┘
n8n (formulario de actas) ──── POST /transcribe ┘ ──► texto ──► Ollama (Qwen3 4B) ──► acta .md
Ver acta ─► «Enviar a Notion» ─► n8n (webhook) ─► Notion (tabla «Actas» + @menciones = aviso)
         └► «Enviar por correo» ─► n8n (webhook) ─► correo con el Word adjunto
```

> Basado en [sandovaledwin/whisper-n8n](https://github.com/sandovaledwin/whisper-n8n), con correcciones de seguridad, de compatibilidad y un instalador para Windows. Ver [docs/COMO-SE-HIZO.md](docs/COMO-SE-HIZO.md).

---

## ZIP o código: ¿qué descargo?

| Quiero… | Descarga | Dónde |
|---|---|---|
| **Usar el transcriptor** (no hace falta saber programar) | **`Transcriptor-Whisper.zip`** — el paquete listo para instalar | Sección **[Releases](../../releases/latest)** de este repositorio (columna derecha) → *Assets* → `Transcriptor-Whisper.zip` |
| **Ver o modificar el código** | La carpeta del proyecto (lo que ves en esta página) | Botón verde **Code** → *Clone* |

> ⚠️ En *Releases* **no** uses los enlaces automáticos «Source code (zip)» / «Source code (tar.gz)»: meten todo en una carpeta extra y no coinciden con las instrucciones de `LEEME PRIMERO.txt`. Descarga siempre `Transcriptor-Whisper.zip`.

Con el ZIP: descomprímelo en `C:\Transcriptor`, haz doble clic en `1-INSTALAR.bat` y sigue [`LEEME PRIMERO.txt`](LEEME%20PRIMERO.txt).

---

## ¿Qué documento leo?

| Si eres… | Lee |
|---|---|
| Usuario que solo quiere transcribir | [`LEEME PRIMERO.txt`](LEEME%20PRIMERO.txt) |
| Quien quiere entender cómo funciona por dentro | [`docs/ARQUITECTURA.md`](docs/ARQUITECTURA.md) |
| Quien quiere modificar la interfaz web o su API | [`docs/INTERFAZ.md`](docs/INTERFAZ.md) |
| Quien quiere modificar o rehacer los flujos de n8n | [`docs/WORKFLOWS.md`](docs/WORKFLOWS.md) |
| Quien mantiene el instalador o genera el ZIP | [`docs/SCRIPTS.md`](docs/SCRIPTS.md) |
| Quien quiere replicar el proyecto desde cero o saber por qué está hecho así | [`docs/COMO-SE-HIZO.md`](docs/COMO-SE-HIZO.md) |

---

## Requisitos

- Windows 10 u 11 (64 bits) con virtualización activada (la usa WSL2).
- 16 GB de RAM recomendados. Con 8 GB funciona la transcripción, pero **no** las actas con IA (Whisper + la IA + Docker ocupan unos 7,5 GB).
- Unos 25 GB libres en disco.
- Internet **solo** durante la instalación (descarga unos 9 GB).
- **No** hace falta tarjeta gráfica (NVIDIA): funciona con el procesador.
- **No** hace falta Git, Python, Node ni Visual Studio Code.

## Instalación rápida

1. Descomprime el ZIP en `C:\Transcriptor` (evita Escritorio, Descargas, OneDrive y rutas con tildes o eñes).
2. Doble clic en **`1-INSTALAR.bat`**. Si no tienes Docker Desktop, se ofrece a instalarlo; después pide reiniciar y volver a ejecutarlo.
3. Al terminar se abre el transcriptor en el navegador.

Uso diario: **`2-INICIAR.bat`** para arrancar, **`3-PARAR.bat`** para apagar. **`4-DESINSTALAR.bat`** lo elimina (sin borrar tus transcripciones).

## Contenido de la carpeta

```
Transcriptor-Whisper/
├── 1-INSTALAR.bat … 4-DESINSTALAR.bat   Lanzadores de doble clic (llaman a scripts\*.ps1)
├── Abrir transcriptor.url               Acceso directo a la interfaz (localhost:9000)
├── Formulario sencillo (n8n).url        Acceso directo al formulario de n8n
├── Acta de reunión (IA).url             Acceso directo al formulario de actas
├── LEEME PRIMERO.txt                    Guía para usuarios
├── README.md                            Este archivo
├── docker-compose.yml                   Define los 4 contenedores (Postgres, n8n, Whisper, Ollama)
├── .env.example                         Plantilla de claves (el instalador crea .env con claves aleatorias)
├── .gitignore / .gitattributes          Qué no se sube a Git y finales de línea de Windows para .bat/.ps1
├── whisper/
│   ├── Dockerfile                       Imagen de Whisper (Python 3.10 + PyTorch CPU + FFmpeg + python-docx)
│   └── app/
│       ├── main.py                      API: cola, historial, edición, exportar y /transcribe para n8n
│       └── static/                      Interfaz web (HTML + CSS + JavaScript, sin dependencias externas)
├── workflow/
│   ├── acta-correo.json                 Flujo n8n: acta → correo con el Word adjunto (botón «Enviar por correo»)
│   ├── acta-notion.json                 Flujo n8n: acta → página en Notion (botón «Enviar a Notion»)
│   ├── acta-reunion.json                Flujo n8n: formulario → texto → IA → acta de reunión
│   ├── formulario-transcribir.json      Flujo n8n: formulario web → texto
│   └── transcribir-audios.json          Flujo n8n: carpeta de audios → textos
├── scripts/                             Lógica del instalador (PowerShell) y generador del ZIP
├── shared-data/
│   ├── actas/                           Actas de reunión generadas con IA (.md)
│   ├── audios/                          Entrada para el flujo por carpeta
│   ├── historial/                       Cada transcripción: su audio y sus datos (se crea al usarlo)
│   └── transcripciones/                 Copia .txt de todas las transcripciones
└── docs/                                Documentación técnica
```

## Direcciones

| Qué | Dirección |
|---|---|
| **Transcriptor (interfaz principal)** | http://localhost:9000 |
| Formulario sencillo | http://localhost:5678/form/transcribir |
| **Acta de reunión (IA)** | http://localhost:5678/form/acta |
| Panel de n8n (editar flujos) | http://localhost:5678 |
| API de Whisper (documentación interactiva) | http://localhost:9000/docs |
| API de Ollama (solo la usa n8n) | http://localhost:11434 |

Solo son accesibles desde el propio ordenador (no desde la red local).

## Rendimiento orientativo

Medido en un portátil de gama media sin GPU (solo procesador), modelo `base`: un audio de 2 min 45 s tardó **36 segundos** (≈ 1/5 de su duración). Una reunión de 2 horas rondaría los 25-30 minutos (estimado, no medido).

**Actas** (mismo portátil, modelo `qwen3:4b-instruct`): una reunión de 2 minutos tardó entre **3 min 10 s y 4 min** en total (3 pruebas), de los que unos 3 minutos son de la IA. Lo que más pesa es la longitud de la transcripción; para una reunión de 1 hora no está medido (previsiblemente de 15 a 30 minutos de IA).

## Limitaciones

- No distingue quién habla. En las actas, cuando alguien dice «yo me encargo», la IA puede equivocarse de responsable; escribir los participantes en el formulario ayuda mucho.
- Las actas las redacta un modelo pequeño: son un borrador que hay que **revisar** antes de distribuir.
- Una transcripción de más de ~1 h 15 min de conversación no se puede resumir de una vez: el formulario de actas da un error (la transcripción sí queda en el historial).
- La IA de las actas ocupa unos 3,5 GB de RAM mientras trabaja y los libera 10 minutos después.
- El modelo `base` es rápido pero comete errores con nombres propios, términos técnicos, ruido o música.
- Se transcribe **un audio cada vez** (Whisper ya usa todo el procesador); los demás esperan en cola.
- Los flujos de n8n esperan como máximo **30 minutos** por audio (incluida la espera en cola); para audios de más de ~2 h hay que subir ese límite. La interfaz web no tiene ese límite.
- Instalador probado solo en Windows 11.

## Licencias y créditos

- **Whisper** — OpenAI, licencia MIT.
- **Ollama** — licencia MIT. **Qwen3** (modelo de las actas) — Alibaba, licencia Apache 2.0.
- **n8n** — n8n GmbH, [Sustainable Use License](https://docs.n8n.io/sustainable-use-license/): uso interno gratuito permitido.
- **Repositorio base** — [sandovaledwin/whisper-n8n](https://github.com/sandovaledwin/whisper-n8n). Su README indica "MIT (or your preferred license)" pero no incluye archivo `LICENSE`; conviene confirmarlo con su autor antes de publicar este proyecto en un repositorio público.
