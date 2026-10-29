# Arranca el Transcriptor (ya instalado) y abre el formulario en el navegador.
. "$PSScriptRoot\comun.ps1"

Escribir-Titulo 'INICIANDO EL TRANSCRIPTOR'

if (-not (Docker-Instalado) -or -not (Test-Path '.env')) {
    Escribir-Error 'El transcriptor no está instalado todavía. Haz doble clic en 1-INSTALAR.bat'
    Terminar 1
}
if (-not (Asegurar-Motor-Docker)) { Terminar 1 }

Escribir-Paso 'Arrancando los programas'
# Sin --build: si falta la imagen de Whisper es que no se completó la instalación
cmd /c "docker image inspect transcriptor-whisper >nul 2>&1"
if ($LASTEXITCODE -ne 0) {
    Escribir-Error 'La instalación no se completó. Haz doble clic en 1-INSTALAR.bat'
    Terminar 1
}
docker compose up -d
if ($LASTEXITCODE -ne 0) { Escribir-Error 'No se pudieron arrancar los programas.'; Terminar 1 }

if (-not (Esperar-Url $UrlFormulario 300 'Esperando al formulario')) {
    Escribir-Error 'El formulario no responde. Espera un par de minutos y vuelve a intentarlo.'
    Terminar 1
}
if (-not (Esperar-Url $UrlEstadoWhisper 300 'Esperando a Whisper')) {
    Escribir-Error 'Whisper no responde. Espera un par de minutos y vuelve a intentarlo.'
    Terminar 1
}

Escribir-Titulo 'TRANSCRIPTOR LISTO'
Write-Host "   Transcriptor:         $UrlInterfaz" -ForegroundColor Green
Write-Host "   Formulario sencillo:  $UrlFormulario"
Write-Host "   Acta de reunión (IA): $UrlActa"
Start-Process $UrlInterfaz
Terminar 0
