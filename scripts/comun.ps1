# Funciones compartidas por los scripts de instalar / iniciar / parar / desinstalar.
# Se usa $ErrorActionPreference = 'Continue' y se comprueba $LASTEXITCODE a mano:
# en Windows PowerShell 5.1 redirigir la salida de error de un programa con 'Stop' lanza excepciones falsas.
$ErrorActionPreference = 'Continue'

$Raiz = Split-Path -Parent $PSScriptRoot
Set-Location $Raiz

$UrlInterfaz = 'http://localhost:9000'
$UrlEstadoWhisper = 'http://localhost:9000/api/estado'
$UrlFormulario = 'http://localhost:5678/form/transcribir'
$UrlActa = 'http://localhost:5678/form/acta'
# Modelo de lenguaje de Ollama que redacta las actas
$ModeloIA = 'qwen3:4b-instruct'
$DockerDesktopExe = 'C:\Program Files\Docker\Docker\Docker Desktop.exe'

function Escribir-Titulo($texto) {
    Write-Host ''
    Write-Host ('=' * 60) -ForegroundColor Cyan
    Write-Host "  $texto" -ForegroundColor Cyan
    Write-Host ('=' * 60) -ForegroundColor Cyan
}
function Escribir-Paso($texto)  { Write-Host ''; Write-Host ">> $texto" -ForegroundColor Yellow }
function Escribir-Ok($texto)    { Write-Host "   [OK] $texto" -ForegroundColor Green }
function Escribir-Aviso($texto) { Write-Host "   [!]  $texto" -ForegroundColor Magenta }
function Escribir-Error($texto) { Write-Host ''; Write-Host "   [ERROR] $texto" -ForegroundColor Red }

function Preguntar-SiNo($pregunta) {
    $r = Read-Host "   $pregunta (S/N)"
    return $r -match '^[sS]'
}

# Recarga el PATH por si Docker se acaba de instalar en esta sesión
function Actualizar-Path {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
}

function Docker-Instalado {
    Actualizar-Path
    return [bool](Get-Command docker -ErrorAction SilentlyContinue) -or (Test-Path $DockerDesktopExe)
}

function Motor-Docker-Activo {
    cmd /c "docker info >nul 2>&1"
    return $LASTEXITCODE -eq 0
}

# Abre Docker Desktop si hace falta y espera a que el motor responda
function Asegurar-Motor-Docker {
    if (Motor-Docker-Activo) { Escribir-Ok 'Docker está en marcha.'; return $true }

    Escribir-Aviso 'Docker Desktop no está en marcha. Abriéndolo...'
    if (Test-Path $DockerDesktopExe) { Start-Process $DockerDesktopExe }
    Write-Host '   Si es la primera vez, en la ventana de Docker Desktop ACEPTA LAS CONDICIONES'
    Write-Host '   (puedes saltarte el inicio de sesión: no hace falta cuenta).'
    Write-Host -NoNewline '   Esperando a Docker (hasta 5 minutos) '
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 5
        Write-Host -NoNewline '.'
        if (Motor-Docker-Activo) { Write-Host ''; Escribir-Ok 'Docker está en marcha.'; return $true }
    }
    Write-Host ''
    Escribir-Error 'Docker no ha arrancado a tiempo. Abre Docker Desktop, espera a que ponga "Engine running" y vuelve a intentarlo.'
    return $false
}

# Espera a que una dirección web responda (código 2xx/3xx)
function Esperar-Url($url, $segundos, $mensaje) {
    Write-Host -NoNewline "   $mensaje "
    $limite = (Get-Date).AddSeconds($segundos)
    while ((Get-Date) -lt $limite) {
        try {
            Invoke-WebRequest $url -UseBasicParsing -TimeoutSec 5 | Out-Null
            Write-Host ''
            return $true
        } catch { Start-Sleep -Seconds 5; Write-Host -NoNewline '.' }
    }
    Write-Host ''
    return $false
}

function Terminar($codigo) {
    Write-Host ''
    exit $codigo
}
