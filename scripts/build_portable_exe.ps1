<#
.SYNOPSIS
    Compila o ESP Universal Framework Installer em um executavel portatil unico (dist\EUFI-Installer.exe).
#>
$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repoRoot
try {
    Write-Host "[EUFI] Building portable executable dist\EUFI-Installer.exe..." -ForegroundColor Cyan
    python -m PyInstaller --clean --noconfirm eufi.spec
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller build failed with exit code $LASTEXITCODE"
    }

    $exePath = Join-Path $repoRoot "dist\EUFI-Installer.exe"
    if (-not (Test-Path $exePath)) {
        throw "Expected executable not found: $exePath"
    }

    $sizeMb = [Math]::Round((Get-Item $exePath).Length / 1MB, 2)
    Write-Host "[OK] Executavel portatil gerado: $exePath ($sizeMb MB)" -ForegroundColor Green
} finally {
    Pop-Location
}
