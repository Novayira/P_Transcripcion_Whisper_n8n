# Instalación completa del Transcriptor: Docker, claves, contenedores, modelo de IA y workflows de n8n.
# Se puede ejecutar varias veces sin problema (no borra datos).
. "$PSScriptRoot\comun.ps1"

Escribir-Titulo 'INSTALACIÓN DEL TRANSCRIPTOR DE AUDIO (Whisper + n8n + Ollama)'
Write-Host "   Carpeta: $Raiz"

# --- 1. Ubicación de la carpeta -------------------------------------------
if ($Raiz -match 'OneDrive' -or $Raiz -match '[^\x00-\x7F]') {
    Escribir-Aviso 'La carpeta está dentro de OneDrive o su ruta tiene tildes/eñes.'
    Escribir-Aviso 'Docker puede dar problemas ahí. Se recomienda mover la carpeta a  C:\Transcriptor'
    if (-not (Preguntar-SiNo '¿Quieres continuar igualmente?')) { Terminar 1 }
}

# --- 2. Docker Desktop ----------------------------------------------------
Escribir-Paso 'Paso 1 de 5: comprobando Docker Desktop'
if (-not (Docker-Instalado)) {
    Escribir-Aviso 'Docker Desktop no está instalado. Es el programa que ejecuta el transcriptor.'
    if (-not (Preguntar-SiNo '¿Quieres instalarlo ahora? (tarda unos minutos y pedirá permisos de administrador)')) {
        Write-Host '   Puedes descargarlo a mano desde: https://www.docker.com/products/docker-desktop/'
        Terminar 1
    }
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install --id Docker.DockerDesktop -e --accept-package-agreements --accept-source-agreements
    } else {
        Escribir-Aviso 'No se encuentra "winget". Se abrirá la página de descarga de Docker Desktop.'
        Start-Process 'https://www.docker.com/products/docker-desktop/'
    }
    Write-Host ''
    Write-Host '   SIGUIENTES PASOS:' -ForegroundColor Cyan
    Write-Host '   1. REINICIA el ordenador.'
    Write-Host '   2. Abre "Docker Desktop" desde el menú Inicio y acepta las condiciones.'
    Write-Host '      (Si te pide instalar o actualizar WSL, acepta.)'
    Write-Host '   3. Vuelve a hacer doble clic en  1-INSTALAR.bat'
    Terminar 0
}
Escribir-Ok 'Docker Desktop está instalado.'
if (-not (Asegurar-Motor-Docker)) { Terminar 1 }

# --- 3. Claves privadas (.env) --------------------------------------------
Escribir-Paso 'Paso 2 de 5: preparando la configuración'
if (-not (Test-Path '.env')) {
    function Nueva-Clave {
        $b = New-Object byte[] 32
        [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
        -join ($b | ForEach-Object { $_.ToString('x2') })
    }
    $c = Get-Content '.env.example' -Raw
    $c = $c -replace 'POSTGRES_PASSWORD=.*', ('POSTGRES_PASSWORD=' + (Nueva-Clave))
    $c = $c -replace 'N8N_ENCRYPTION_KEY=.*', ('N8N_ENCRYPTION_KEY=' + (Nueva-Clave))
    $c = $c -replace 'N8N_USER_MANAGEMENT_JWT_SECRET=.*', ('N8N_USER_MANAGEMENT_JWT_SECRET=' + (Nueva-Clave))
    [IO.File]::WriteAllText((Join-Path $Raiz '.env'), $c)
    Escribir-Ok 'Claves privadas generadas (archivo .env).'
} else {
    Escribir-Ok 'Ya existía la configuración (.env); se mantiene.'
}
New-Item -ItemType Directory -Force 'shared-data\audios', 'shared-data\transcripciones', 'shared-data\actas' | Out-Null

# --- 4. Construir y arrancar ----------------------------------------------
Escribir-Paso 'Paso 3 de 5: descargando y preparando los programas'
Write-Host '   La PRIMERA vez tarda entre 20 y 60 minutos (descarga unos 9 GB).'
Write-Host '   No cierres esta ventana aunque parezca parada.'
# La imagen se construye con "docker build": Docker Compose v5 siempre usa "bake",
# que falla de forma intermitente en Windows ("failed to execute bake: exit status 1")
docker build -t transcriptor-whisper .\whisper
if ($LASTEXITCODE -eq 0) { docker compose up -d }
if ($LASTEXITCODE -ne 0) {
    Escribir-Error 'Ha fallado la descarga o el arranque. Revisa tu conexión a Internet y vuelve a ejecutar 1-INSTALAR.bat'
    Terminar 1
}
Escribir-Ok 'Programas descargados y arrancados.'

Escribir-Paso 'Paso 4 de 5: esperando a que todo esté listo'
if (-not (Esperar-Url 'http://localhost:5678/healthz' 300 'Arrancando n8n')) {
    Escribir-Error 'n8n no responde. Prueba a ejecutar 2-INICIAR.bat en unos minutos.'
    Terminar 1
}
Escribir-Ok 'n8n listo.'
if (-not (Esperar-Url $UrlEstadoWhisper 900 'Arrancando Whisper (la primera vez descarga el modelo de voz)')) {
    Escribir-Error 'Whisper no responde. Prueba a ejecutar 2-INICIAR.bat en unos minutos.'
    Terminar 1
}
Escribir-Ok 'Whisper listo.'
Write-Host "   Descargando el modelo de IA para las actas ($ModeloIA, unos 2,5 GB)..."
docker compose exec -T ollama ollama pull $ModeloIA
if ($LASTEXITCODE -ne 0) {
    Escribir-Error 'No se pudo descargar el modelo de IA. Revisa tu conexión a Internet y vuelve a ejecutar 1-INSTALAR.bat'
    Terminar 1
}
Escribir-Ok 'Modelo de IA listo.'

# --- 5. Workflows de n8n --------------------------------------------------
Escribir-Paso 'Paso 5 de 5: configurando los formularios de transcripción y de actas'
# Credenciales de Notion y de correo: si ya se crearon en n8n, los flujos de envío las usan
# (el JSON lleva un marcador en lugar del id). Por eso, tras crearlas, basta con volver a
# ejecutar 1-INSTALAR.bat para conectarlas.
$creds = docker compose exec -T -e N8N_RUNNERS_BROKER_PORT=5690 n8n sh -c 'n8n export:credentials --all --output=/tmp/cred.json >/dev/null 2>&1; cat /tmp/cred.json 2>/dev/null; rm -f /tmp/cred.json' | Out-String
$creds = if ($creds.Trim()) { @(($creds | ConvertFrom-Json) | ForEach-Object { $_ }) } else { @() }
$conectadas = @()
foreach ($c in @(('acta-notion.json', 'notionApi', 'CREDENCIAL_NOTION', 'Notion'), ('acta-correo.json', 'smtp', 'CREDENCIAL_CORREO', 'correo'))) {
    $json = [IO.File]::ReadAllText("$Raiz\workflow\$($c[0])", [Text.Encoding]::UTF8)
    $cred = $creds | Where-Object { $_.type -eq $c[1] } | Select-Object -First 1
    if ($cred) { $json = $json.Replace('"' + $c[2] + '"', '"' + $cred.id + '"'); $conectadas += $c[3] }
    [IO.File]::WriteAllText("$env:TEMP\$($c[0])", $json, (New-Object Text.UTF8Encoding $false))
    docker compose cp "$env:TEMP\$($c[0])" "n8n:/tmp/$($c[0])" | Out-Null
    Remove-Item "$env:TEMP\$($c[0])"
}

foreach ($f in 'transcribir-audios.json', 'formulario-transcribir.json', 'acta-reunion.json', 'acta-notion.json', 'acta-correo.json') {
    if ($f -notlike 'acta-[nc]*') { docker compose cp ".\workflow\$f" "n8n:/tmp/$f" | Out-Null }
    # Puerto alternativo: el n8n en marcha ya usa el 5679 para sus procesos internos
    docker compose exec -T -e N8N_RUNNERS_BROKER_PORT=5690 n8n n8n import:workflow "--input=/tmp/$f" | Out-Null
    if ($LASTEXITCODE -ne 0) { Escribir-Error "No se pudo importar $f"; Terminar 1 }
}
foreach ($id in 'Dbqa9QP06vsMRI5I', 'Acta7Rq2Lm9XwP4e', 'Notion3Kx8Vb5QmZ', 'Correo5Tn7Wq2HsL') {
    docker compose exec -T -e N8N_RUNNERS_BROKER_PORT=5690 n8n n8n publish:workflow "--id=$id" | Out-Null
    if ($LASTEXITCODE -ne 0) { Escribir-Error 'No se pudieron activar los formularios.'; Terminar 1 }
}
docker compose restart n8n | Out-Null
if (-not (Esperar-Url $UrlFormulario 300 'Activando el formulario')) {
    Escribir-Error 'El formulario no responde. Prueba a ejecutar 2-INICIAR.bat en unos minutos.'
    Terminar 1
}
if (-not (Esperar-Url $UrlActa 120 'Activando el formulario de actas')) {
    Escribir-Error 'El formulario de actas no responde. Prueba a ejecutar 2-INICIAR.bat en unos minutos.'
    Terminar 1
}
Escribir-Ok 'Formularios activos.'
foreach ($envio in 'Notion', 'correo') {
    if ($conectadas -contains $envio) { Escribir-Ok "Envío de actas por $envio conectado." }
    else { Write-Host "   (Envío de actas por $envio sin conectar: es opcional, ver ""LEEME PRIMERO.txt"")" }
}

# --- Fin --------------------------------------------------------------------
Escribir-Titulo 'INSTALACIÓN TERMINADA'
Write-Host "   Transcriptor:         $UrlInterfaz" -ForegroundColor Green
Write-Host '   (también con doble clic en "Abrir transcriptor")'
Write-Host "   Formulario sencillo:  $UrlFormulario"
Write-Host "   Acta de reunión (IA): $UrlActa"
Write-Host ''
Write-Host '   Cada día:  2-INICIAR.bat para arrancar  |  3-PARAR.bat para apagar'
Start-Process $UrlInterfaz
Terminar 0
