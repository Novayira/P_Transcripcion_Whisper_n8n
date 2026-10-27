# Transcriptor de audio local (Whisper + n8n)

Convierte audios (reuniones, clases, entrevistas, notas de voz…) en texto **en tu propio portátil**: gratis, sin cuentas en la nube y sin que el audio salga del equipo.

Se usa desde una página web local (`http://localhost:9000`):

- **Transcribir**: arrastra uno o varios audios; se transcriben en cola, uno tras otro, con barra de progreso y tiempo restante.
- **Historial**: todas las transcripciones con fecha, duración e idioma, y buscador por nombre o por el texto.
- **Reproductor sincronizado**: al pulsar una frase, el audio salta a ese momento y la frase que suena se resalta.
- **Editar** el texto y el título en el navegador; **descargar** en `.txt`, Word (`.docx`) o subtítulos (`.srt`).
- Modo claro y oscuro; funciona también en pantallas pequeñas.

Se mantiene además el **formulario sencillo de n8n** (`http://localhost:5678/form/transcribir`), de un audio cada vez, y un flujo que transcribe una **carpeta** de audios. Todo lo que transcriben aparece también en el historial.

```
Navegador ──► Interfaz web + API (FastAPI) ──► cola ──► Whisper (IA de voz a texto) ──► historial + .txt
                    ▲
n8n (formulario / carpeta) ─── POST /transcribe ┘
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
- 8 GB de RAM como mínimo (16 GB recomendado) y unos 10 GB libres en disco.
- Internet **solo** durante la instalación (descarga unos 3 GB).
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
├── LEEME PRIMERO.txt                    Guía para usuarios
├── README.md                            Este archivo
├── docker-compose.yml                   Define los 3 contenedores (Postgres, n8n, Whisper)
├── .env.example                         Plantilla de claves (el instalador crea .env con claves aleatorias)
├── .gitignore / .gitattributes          Qué no se sube a Git y finales de línea de Windows para .bat/.ps1
├── whisper/
│   ├── Dockerfile                       Imagen de Whisper (Python 3.10 + PyTorch CPU + FFmpeg + python-docx)
│   └── app/
│       ├── main.py                      API: cola, historial, edición, exportar y /transcribe para n8n
│       └── static/                      Interfaz web (HTML + CSS + JavaScript, sin dependencias externas)
├── workflow/
│   ├── formulario-transcribir.json      Flujo n8n: formulario web → texto
│   └── transcribir-audios.json          Flujo n8n: carpeta de audios → textos
├── scripts/                             Lógica del instalador (PowerShell) y generador del ZIP
├── shared-data/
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
| Panel de n8n (editar flujos) | http://localhost:5678 |
| API de Whisper (documentación interactiva) | http://localhost:9000/docs |

Solo son accesibles desde el propio ordenador (no desde la red local).

## Rendimiento orientativo

Medido en un portátil Intel i5-8265U, 16 GB de RAM, sin GPU, modelo `base`: un audio de 2 min 45 s tardó **36 segundos** (≈ 1/5 de su duración). Una reunión de 2 horas rondaría los 25-30 minutos (estimado, no medido).

## Limitaciones

- Solo **transcribe**: no resume ni saca conclusiones (ver ideas en [docs/WORKFLOWS.md](docs/WORKFLOWS.md#ideas-de-ampliación)).
- No distingue quién habla.
- El modelo `base` es rápido pero comete errores con nombres propios, términos técnicos, ruido o música.
- Se transcribe **un audio cada vez** (Whisper ya usa todo el procesador); los demás esperan en cola.
- Los flujos de n8n esperan como máximo **30 minutos** por audio (incluida la espera en cola); para audios de más de ~2 h hay que subir ese límite. La interfaz web no tiene ese límite.
- Instalador probado solo en Windows 11.

## Licencias y créditos

- **Whisper** — OpenAI, licencia MIT.
- **n8n** — n8n GmbH, [Sustainable Use License](https://docs.n8n.io/sustainable-use-license/): uso interno gratuito permitido.
- **Repositorio base** — [sandovaledwin/whisper-n8n](https://github.com/sandovaledwin/whisper-n8n). Su README indica "MIT (or your preferred license)" pero no incluye archivo `LICENSE`; conviene confirmarlo con su autor antes de publicar este proyecto en un repositorio público.
