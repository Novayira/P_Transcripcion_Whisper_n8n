# Genera Transcriptor-Whisper.zip (en la carpeta superior) para repartir el proyecto.
# Excluye las claves (.env), Git y los audios/transcripciones de shared-data.
. "$PSScriptRoot\comun.ps1"
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem

$Zip = Join-Path (Split-Path -Parent $Raiz) 'Transcriptor-Whisper.zip'
Escribir-Titulo 'GENERANDO EL ZIP'

$archivos = Get-ChildItem $Raiz -Recurse -File -Force | ForEach-Object {
    $_.FullName.Substring($Raiz.Length + 1)
} | Where-Object {
    $_ -ne '.env' -and
    $_ -notmatch '^\.git(\\|$)' -and
    $_ -notmatch '\.zip$' -and
    $_ -notmatch '(^|\\)__pycache__\\' -and
    ($_ -notmatch '^shared-data\\' -or $_ -match '\\\.gitkeep$')
}

if (Test-Path $Zip) { Remove-Item $Zip }
$z = [IO.Compression.ZipFile]::Open($Zip, 'Create')
try {
    foreach ($a in $archivos) {
        [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($z, (Join-Path $Raiz $a), ($a -replace '\\', '/')) | Out-Null
        Write-Host "   + $a"
    }
} finally { $z.Dispose() }

Escribir-Ok "ZIP creado: $Zip ($([math]::Round((Get-Item $Zip).Length / 1KB)) KB, $($archivos.Count) archivos)"
Terminar 0
