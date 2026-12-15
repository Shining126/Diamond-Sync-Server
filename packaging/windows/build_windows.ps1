param(
    [string]$Version = "1.0.2"
)
$ErrorActionPreference = "Stop"

$Root = Resolve-Path "$PSScriptRoot\..\.."
Set-Location $Root

$Py = if (Test-Path ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "python" }

Write-Host "==> Installo PyInstaller (se assente)..." -ForegroundColor Cyan
& $Py -m pip install --upgrade pyinstaller
if ($LASTEXITCODE -ne 0) { throw "Installazione PyInstaller fallita (exit $LASTEXITCODE)" }

Write-Host "==> Compilo eseguibile Windows (con icona Diamond Sync) via PyInstaller..." -ForegroundColor Cyan
& $Py -m PyInstaller --clean --noconfirm "packaging\windows\diamond_sync.spec"
if ($LASTEXITCODE -ne 0) { throw "Compilazione PyInstaller fallita (exit $LASTEXITCODE)" }

$DistDir = Join-Path $Root "dist\DiamondSyncServer"
Copy-Item "example\config.example.toml" (Join-Path $DistDir "config.toml") -Force
Copy-Item "README.md" (Join-Path $DistDir "README.md") -Force

$ZipOut = Join-Path $Root "dist\DiamondSyncServer-v$Version-windows-x64-portable.zip"
if (Test-Path $ZipOut) { Remove-Item $ZipOut -Force }
Compress-Archive -Path "$DistDir\*" -DestinationPath $ZipOut
Write-Host "==> Creato archivio portable: $ZipOut" -ForegroundColor Green
