# Instalador, scripts y mantenimiento

## Cómo encajan

```
1-INSTALAR.bat ─┐
2-INICIAR.bat  ─┼─► powershell -NoProfile -ExecutionPolicy Bypass -File scripts\<x>.ps1 ─► . comun.ps1
3-PARAR.bat    ─┤
4-DESINSTALAR  ─┘
```

- Los `.bat` existen solo para poder hacer **doble clic**: Windows no ejecuta `.ps1` con doble clic y por defecto bloquea scripts (`ExecutionPolicy`). `-ExecutionPolicy Bypass` lo permite solo para esa ejecución, sin cambiar la configuración del equipo. Terminan con `pause` para que la ventana no se cierre y se pueda leer el resultado.
- Los `.bat` son ASCII puro; los `.ps1` están guardados en **UTF-8 con BOM**. Windows PowerShell 5.1 lee los archivos sin BOM como ANSI y las tildes y eñes salen rotas. Si editas un `.ps1`, guárdalo de nuevo como "UTF-8 con BOM".
- Todos los scripts trabajan en la carpeta raíz del proyecto, sea cual sea (`comun.ps1` hace `Set-Location` a la carpeta padre de `scripts\`).

## `scripts/comun.ps1` (funciones compartidas)

| Función / variable | Qué hace |
|---|---|
| `$Raiz` | Carpeta raíz del proyecto |
| `$UrlFormulario` | `http://localhost:5678/form/transcribir` |
| `Escribir-Titulo/Paso/Ok/Aviso/Error` | Mensajes con colores |
| `Preguntar-SiNo` | Pregunta S/N |
| `Actualizar-Path` | Recarga el PATH del sistema (necesario si Docker se acaba de instalar y la ventana no lo ve) |
| `Docker-Instalado` | ¿Existe el comando `docker` o `Docker Desktop.exe`? |
| `Motor-Docker-Activo` | `docker info` responde |
| `Asegurar-Motor-Docker` | Si el motor no está en marcha, abre Docker Desktop y espera hasta 5 min |
| `Esperar-Url` | Repite peticiones a una URL hasta que responda o se agote el tiempo |

Se usa `$ErrorActionPreference = 'Continue'` y se comprueba `$LASTEXITCODE` a mano: en PowerShell 5.1, con `Stop`, cualquier texto que un programa externo (docker) escriba por la salida de error se convierte en una excepción falsa. Las comprobaciones de Docker usan `cmd /c "... >nul 2>&1"` por el mismo motivo.

## `instalar.ps1`

Se puede ejecutar varias veces: continúa donde se quedó y no borra datos.

| Paso | Qué hace |
|---|---|
| 0 | Avisa si la carpeta está en OneDrive o su ruta tiene caracteres no ASCII (problemas con montajes de Docker) |
| 1 · Docker | Si no está instalado, ofrece instalarlo con `winget install --id Docker.DockerDesktop -e` (o abre la web si no hay winget), indica reiniciar y termina. Si está, se asegura de que el motor está en marcha |
| 2 · Configuración | Si no existe `.env`, lo crea desde `.env.example` sustituyendo `POSTGRES_PASSWORD`, `N8N_ENCRYPTION_KEY` y `N8N_USER_MANAGEMENT_JWT_SECRET` por 64 caracteres hexadecimales aleatorios. Crea `shared-data\audios` y `shared-data\transcripciones` |
| 3 · Contenedores | `docker build -t transcriptor-whisper .\whisper` y después `docker compose up -d`. No se usa `docker compose up --build`: Docker Compose v5 construye siempre con *bake*, que falla de forma intermitente en Windows |
| 4 · Espera | `http://localhost:5678/healthz` (hasta 5 min) y `http://localhost:9000/api/estado` (hasta 15 min: la primera vez Whisper descarga el modelo) |
| 5 · Flujos | Busca las credenciales de Notion y de correo en n8n (`n8n export:credentials`) y, si las hay, pone sus ids en `acta-notion.json` y `acta-correo.json` (en lugar de `CREDENCIAL_NOTION` / `CREDENCIAL_CORREO`). Copia los cinco JSON al contenedor, los importa (`n8n import:workflow`, con `N8N_RUNNERS_BROKER_PORT=5690`), publica los formularios y los flujos de Notion y correo (`publish:workflow`), reinicia n8n y espera a que los formularios respondan |
| Fin | Abre la interfaz (`http://localhost:9000`) en el navegador |

No crea cuenta de n8n: el formulario funciona sin ella. La cuenta solo se pide al abrir el panel (http://localhost:5678) para editar flujos, y es local.

## `iniciar.ps1`
Comprueba que hay instalación (`.env` e imagen `transcriptor-whisper`; si falta, remite a `1-INSTALAR.bat`), asegura el motor de Docker, `docker compose up -d` **sin** `--build`, espera al formulario y a Whisper (`/api/estado`) y abre la interfaz en el navegador.

## `parar.ps1`
`docker compose stop`: apaga los contenedores sin borrar nada. Docker Desktop sigue abierto (se puede cerrar desde el icono de la ballena).

## `desinstalar.ps1`
Pide escribir `SI` y ejecuta `docker compose down -v --rmi all` (contenedores, volúmenes e imágenes del proyecto, ~14 GB) y borra `.env`. **No** toca `shared-data` (historial y `.txt`) ni desinstala Docker Desktop: al reinstalar, el historial vuelve a aparecer.

## `crear-zip.ps1` (para quien mantiene el proyecto)

Ver [Regenerar el ZIP](#regenerar-el-zip).

---

## Comandos manuales útiles

Ejecutar en PowerShell **dentro de la carpeta del proyecto**:

| Acción | Comando |
|---|---|
| Ver estado | `docker compose ps` |
| Logs de Whisper / n8n | `docker compose logs whisper --tail 50` / `docker compose logs n8n --tail 50` |
| Reconstruir Whisper tras tocar `main.py`, `static/` o el `Dockerfile` | `docker build -t transcriptor-whisper .\whisper; docker compose up -d` |
| Probar cambios de la interfaz sin reconstruir | `docker cp .\whisper\app\. transcriptor-whisper-1:/app/; docker restart transcriptor-whisper-1` |
| Reiniciar n8n | `docker compose restart n8n` |
| Apagar y quitar contenedores (conserva datos) | `docker compose down` |
| Borrar todo, incluidos flujos y cuenta | `docker compose down -v` ⚠️ |

## Solución de problemas

| Síntoma | Causa / solución |
|---|---|
| `docker` no se reconoce | PATH no actualizado tras instalar Docker. Cerrar la ventana y volver a abrir (o reiniciar) |
| "Docker no ha arrancado a tiempo" | Abrir Docker Desktop, aceptar condiciones, esperar a **Engine running** y repetir. Si pide WSL, aceptar o ejecutar `wsl --update` |
| `failed to execute bake: exit status 1` | Se construyó con `docker compose build/up --build`. Construir con `docker build -t transcriptor-whisper .\whisper` (los scripts ya lo hacen) |
| `/` en el puerto 9000 da 404 o se ve la página antigua | La imagen es de una versión anterior: reconstruir (fila de arriba) o volver a ejecutar `1-INSTALAR.bat` |
| Un audio se queda "En cola" mucho tiempo | Hay otro delante (se hacen de uno en uno). Si nada avanza: `docker compose logs whisper --tail 50` |
| La construcción se corta | Conexión a Internet; volver a ejecutar `1-INSTALAR.bat` |
| `/form/transcribir` da 404 | El formulario no está publicado o n8n no se reinició. Repetir el paso 5 (o `1-INSTALAR.bat`) |
| "port 5679 in use" al ejecutar comandos `n8n` | Añadir `-e N8N_RUNNERS_BROKER_PORT=5690` al `docker compose exec` |
| Texto en otro idioma o una frase repetida sin parar | Idioma mal detectado; elegir el idioma en el formulario |
| La página se queda esperando en audios muy largos | Se superó el *timeout* de 30 min; subirlo en el nodo HTTP ([WORKFLOWS.md](WORKFLOWS.md)) |
| Tildes rotas en la ventana negra | El `.ps1` se guardó sin BOM; volver a guardarlo como UTF-8 con BOM |
| Ejecuciones "waiting" en el historial de n8n | Formularios abiertos y no enviados; inofensivo |

---

## Regenerar el ZIP

Tras cambiar cualquier archivo, desde la carpeta del proyecto:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\crear-zip.ps1
```

Crea `Transcriptor-Whisper.zip` en la carpeta **superior** a la del proyecto, con los archivos directamente en la raíz del ZIP (sin carpeta intermedia, como indica `LEEME PRIMERO.txt`). Excluye `.env`, `.git` y el contenido de `shared-data` (deja solo las carpetas vacías).

**Antes de repartirlo**, prueba una instalación limpia: extrae el ZIP en otra carpeta y ejecuta `1-INSTALAR.bat`. Para no chocar con tu instalación, para antes la tuya con `3-PARAR.bat` (usan el mismo nombre de proyecto `transcriptor` y los mismos puertos).

## Actualizar versiones

Las versiones están fijadas a propósito. Para actualizar:

1. Cambia la etiqueta de `n8nio/n8n:` en `docker-compose.yml` o las versiones del `Dockerfile`.
2. Instala, y prueba **los dos flujos** y el formulario (n8n cambia nodos con frecuencia).
3. Si algún nodo cambia, exporta el flujo de nuevo (ver [WORKFLOWS.md](WORKFLOWS.md#modificar-un-flujo-con-seguridad)).
4. Actualiza las versiones citadas en `docs/ARQUITECTURA.md` y regenera el ZIP.
