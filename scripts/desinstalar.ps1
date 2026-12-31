# Elimina contenedores, datos internos e imágenes del Transcriptor (libera unos 14 GB).
# No toca la carpeta shared-data (audios y transcripciones) ni desinstala Docker Desktop.
. "$PSScriptRoot\comun.ps1"

Escribir-Titulo 'DESINSTALAR EL TRANSCRIPTOR'
Write-Host '   Se borrarán los programas descargados y los datos internos de n8n.'
Write-Host '   Tus audios y transcripciones (carpeta shared-data) NO se borran.'
Write-Host '   Docker Desktop NO se desinstala (puedes quitarlo desde Configuración > Aplicaciones).'
Write-Host ''
$r = Read-Host '   Escribe SI (en mayúsculas) para confirmar'
if ($r -cne 'SI') { Escribir-Ok 'Cancelado. No se ha borrado nada.'; Terminar 0 }

if (-not (Asegurar-Motor-Docker)) { Terminar 1 }
docker compose down -v --rmi all
if ($LASTEXITCODE -ne 0) { Escribir-Error 'No se pudo completar la desinstalación.'; Terminar 1 }
Remove-Item '.env' -ErrorAction SilentlyContinue
Escribir-Ok 'Transcriptor desinstalado. Para volver a usarlo, ejecuta 1-INSTALAR.bat'
Terminar 0
