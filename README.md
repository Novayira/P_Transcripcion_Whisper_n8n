# Transcriptor de audio local (Whisper + n8n)

Convierte audios (reuniones, clases, entrevistas, notas de voz…) en texto **en tu propio portátil**: gratis, sin cuentas en la nube y sin que el audio salga del equipo.

Se usa desde un formulario web (`http://localhost:5678/form/transcribir`): subes el audio, esperas, y aparece el texto en pantalla y se descarga un `.txt`.

```
Navegador ──► n8n (formulario + automatización) ──► Whisper (IA de voz a texto) ──► texto .txt
```

> Basado en [sandovaledwin/whisper-n8n](https://github.com/sandovaledwin/whisper-n8n), con correcciones de seguridad, de compatibilidad y un instalador para Windows. Ver [docs/COMO-SE-HIZO.md](docs/COMO-SE-HIZO.md).

---

## ¿Qué documento leo?

| Si eres… | Lee |
|---|---|
| Usuario que solo quiere transcribir | [`LEEME PRIMERO.txt`](LEEME%20PRIMERO.txt) |
| Quien quiere entender cómo funciona por dentro | [`docs/ARQUITECTURA.md`](docs/ARQUITECTURA.md) |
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
3. Al terminar se abre el formulario en el navegador.

Uso diario: **`2-INICIAR.bat`** para arrancar, **`3-PARAR.bat`** para apagar. **`4-DESINSTALAR.bat`** lo elimina (sin borrar tus transcripciones).

## Contenido de la carpeta

```
Transcriptor-Whisper/
├── 1-INSTALAR.bat … 4-DESINSTALAR.bat   Lanzadores de doble clic (llaman a scripts\*.ps1)
├── Abrir transcriptor.url               Acceso directo al formulario
├── LEEME PRIMERO.txt                    Guía para usuarios
├── README.md                            Este archivo
├── docker-compose.yml                   Define los 3 contenedores (Postgres, n8n, Whisper)
├── .env.example                         Plantilla de claves (el instalador crea .env con claves aleatorias)
├── .gitignore                           Qué no se sube a Git (claves, audios, transcripciones)
├── whisper/
│   ├── Dockerfile                       Imagen de Whisper (Python 3.10 + PyTorch CPU + FFmpeg)
│   └── app/main.py                      API web de transcripción (FastAPI)
├── workflow/
│   ├── formulario-transcribir.json      Flujo n8n: formulario web → texto
│   └── transcribir-audios.json          Flujo n8n: carpeta de audios → textos
├── scripts/                             Lógica del instalador (PowerShell) y generador del ZIP
├── shared-data/
│   ├── audios/                          Entrada para el flujo por carpeta
│   └── transcripciones/                 Aquí se guardan todos los .txt
└── docs/                                Documentación técnica
```

## Direcciones

| Qué | Dirección |
|---|---|
| Formulario para transcribir | http://localhost:5678/form/transcribir |
| Panel de n8n (editar flujos) | http://localhost:5678 |
| API de Whisper (documentación interactiva) | http://localhost:9000/docs |

Solo son accesibles desde el propio ordenador (no desde la red local).

## Rendimiento orientativo

Medido en un portátil Intel i5-8265U, 16 GB de RAM, sin GPU, modelo `base`: un audio de 2 min 45 s tardó **36 segundos** (≈ 1/5 de su duración). Una reunión de 2 horas rondaría los 25-30 minutos (estimado, no medido).

## Limitaciones

- Solo **transcribe**: no resume ni saca conclusiones (ver ideas en [docs/WORKFLOWS.md](docs/WORKFLOWS.md#ideas-de-ampliación)).
- No distingue quién habla.
- El modelo `base` es rápido pero comete errores con nombres propios, términos técnicos, ruido o música.
- Cada flujo espera como máximo **30 minutos** de transcripción por audio; para audios de más de ~2 h hay que subir ese límite.
- Instalador probado solo en Windows 11.

## Licencias y créditos

- **Whisper** — OpenAI, licencia MIT.
- **n8n** — n8n GmbH, [Sustainable Use License](https://docs.n8n.io/sustainable-use-license/): uso interno gratuito permitido.
- **Repositorio base** — [sandovaledwin/whisper-n8n](https://github.com/sandovaledwin/whisper-n8n). Su README indica "MIT (or your preferred license)" pero no incluye archivo `LICENSE`; conviene confirmarlo con su autor antes de publicar este proyecto en un repositorio público.
