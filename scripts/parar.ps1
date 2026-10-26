# Apaga el Transcriptor sin borrar nada (libera memoria del portátil).
. "$PSScriptRoot\comun.ps1"

Escribir-Titulo 'PARANDO EL TRANSCRIPTOR'

if (-not (Motor-Docker-Activo)) {
    Escribir-Ok 'Docker no está en marcha: el transcriptor ya está parado.'
    Terminar 0
}
docker compose stop
if ($LASTEXITCODE -ne 0) { Escribir-Error 'No se pudo parar.'; Terminar 1 }
Escribir-Ok 'Transcriptor parado. Tus transcripciones siguen en shared-data\transcripciones'
Write-Host '   Si quieres liberar toda la memoria, cierra también Docker Desktop'
Write-Host '   (icono de la ballena junto al reloj > Quit Docker Desktop).'
Terminar 0
