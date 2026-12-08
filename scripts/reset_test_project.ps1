<#
.SYNOPSIS
    Restaura o projeto base ESP32 (sandbox/esp32-test-project) ao estado inicial limpo,
    apagando todos os modulos, backups (.eufi), arquivos gerados e alteracoes no platformio.ini.

.PARAMETER CleanPio
    Quando informado, tambem apaga a pasta .pio/ (cache de compilacao do PlatformIO).

.EXAMPLE
    .\scripts\reset_test_project.ps1
    .\scripts\reset_test_project.ps1 -CleanPio
#>
param(
    [switch]$CleanPio
)

$ErrorActionPreference = "Stop"
$scriptPath = Join-Path $PSScriptRoot "reset_test_project.py"

if ($CleanPio) {
    python $scriptPath --clean-pio
} else {
    python $scriptPath
}

exit $LASTEXITCODE
