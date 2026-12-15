param(
    [string]$Version = "1.0.1",
    [switch]$RequireMsi
)
$ErrorActionPreference = "Stop"

$Root = Resolve-Path "$PSScriptRoot\..\.."
Set-Location $Root

$DotnetTools = Join-Path $env:USERPROFILE ".dotnet\tools"
if (Test-Path $DotnetTools) {
    $env:PATH = "$DotnetTools;$env:PATH"
}

$Py = if (Test-Path ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "python" }

Write-Host "==> Installo PyInstaller (se assente)..." -ForegroundColor Cyan
& $Py -m pip install --upgrade pyinstaller
if ($LASTEXITCODE -ne 0) { throw "Installazione PyInstaller fallita (exit $LASTEXITCODE)" }

Write-Host "==> Compilo eseguibile Windows con PyInstaller..." -ForegroundColor Cyan
& $Py -m PyInstaller --clean --noconfirm "packaging\windows\diamond_sync.spec"
if ($LASTEXITCODE -ne 0) { throw "Compilazione PyInstaller fallita (exit $LASTEXITCODE)" }

$DistDir = Join-Path $Root "dist\DiamondSyncServer"
Copy-Item "example\config.example.toml" (Join-Path $DistDir "config.toml") -Force
Copy-Item "README.md" (Join-Path $DistDir "README.md") -Force

$ZipOut = Join-Path $Root "dist\DiamondSyncServer-v$Version-windows-x64-portable.zip"
if (Test-Path $ZipOut) { Remove-Item $ZipOut -Force }
Compress-Archive -Path "$DistDir\*" -DestinationPath $ZipOut
Write-Host "==> Creato archivio portable: $ZipOut" -ForegroundColor Green

if (Get-Command wix -ErrorAction SilentlyContinue) {
    Write-Host "==> Compilo installer .msi con WiX Toolset..." -ForegroundColor Cyan
    $MsiOut = Join-Path $Root "dist\DiamondSyncServer-v$Version-windows-x64.msi"
    wix build "packaging\windows\DiamondSyncServer.wxs" `
        -arch x64 `
        -d "AppVersion=$Version" `
        -d "SourceDir=$DistDir" `
        -o $MsiOut
    if ($LASTEXITCODE -ne 0) { throw "Compilazione WiX MSI fallita (exit $LASTEXITCODE)" }
    Write-Host "==> Creato installer MSI: $MsiOut" -ForegroundColor Green
} elseif ($RequireMsi) {
    throw "WiX Toolset non trovato nel PATH (richiesto da -RequireMsi)."
} else {
    Write-Host "==> WiX Toolset non trovato in locale (installalo con 'dotnet tool install --global wix' oppure usa la GitHub Action release.yml)." -ForegroundColor Yellow
}
