"""Create or reset the sandbox ESP32 PlatformIO test project to its pristine state.

Usage:
    python scripts/reset_test_project.py              # Reset files/EUFI state, keep .pio cache for fast rebuilds
    python scripts/reset_test_project.py --clean-pio  # Full wipe including .pio build cache
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SANDBOX_DIR = REPO_ROOT / "sandbox" / "esp32-test-project"

PRISTINE_FILES: dict[str, str] = {
    "platformio.ini": """; Projeto base ESP32 para testes do ESP Universal Framework Installer (EUFI)
; Execute scripts/reset_test_project.ps1 a qualquer momento para restaurar o estado limpo.

[env:esp32dev]
platform = espressif32
board = esp32dev
framework = arduino
monitor_speed = 115200
board_build.partitions = default.csv
build_flags =
    -DCORE_DEBUG_LEVEL=3
""",
    "include/app_config.h": """#pragma once

// Configuracoes proprias da aplicacao do usuario (nunca devem ser alteradas pelo EUFI)
#define APP_NAME "ESP32 Test Sandbox"
#define APP_VERSION "0.1.0"
#define APP_LED_PIN 2
#define APP_HEARTBEAT_MS 5000
""",
    "src/main.cpp": """#include <Arduino.h>
#include "app_config.h"

// Codigo existente do usuario — o EUFI nunca sobrescreve este arquivo.
// Para testar o firmware apos instalar os modulos pelo Installer, adicione:
//   #include <EufiFramework.h>
// e chame eufi.begin() no setup() e eufi.loop() no loop().

static unsigned long lastHeartbeatMs = 0;
static bool ledState = false;

void setup() {
    Serial.begin(115200);
    pinMode(APP_LED_PIN, OUTPUT);
    digitalWrite(APP_LED_PIN, LOW);

    Serial.println();
    Serial.printf("[%s v%s] Boot concluido.\\n", APP_NAME, APP_VERSION);
}

void loop() {
    unsigned long now = millis();
    if (now - lastHeartbeatMs >= APP_HEARTBEAT_MS) {
        lastHeartbeatMs = now;
        ledState = !ledState;
        digitalWrite(APP_LED_PIN, ledState ? HIGH : LOW);
        Serial.printf("[%s] Heartbeat ativo | Free Heap: %u bytes\\n",
                      APP_NAME, (unsigned)ESP.getFreeHeap());
    }
}
""",
    "README.md": """# ESP32 Test Sandbox

Projeto base PlatformIO (ESP32 + Arduino) criado especificamente para testar 100% do fluxo do **ESP Universal Framework Installer**:

1. Abra o instalador desktop: `python -m installer.gui.app`
2. Clique em **Exemplo** (ou selecione esta pasta `sandbox/esp32-test-project`).
3. Teste diagnóstico, seleção de módulos, opções (PROGMEM/LittleFS, GPIO de recovery), prévia, instalação, compilação de teste, backups, desinstalação e restauração.
4. Para apagar todas as alterações e voltar ao estado limpo inicial:
   ```powershell
   .\\scripts\\reset_test_project.ps1
   ```
   Ou, para apagar também o cache de compilação `.pio/`:
   ```powershell
   .\\scripts\\reset_test_project.ps1 -CleanPio
   ```
""",
}


def reset_sandbox(target_dir: Path = SANDBOX_DIR, clean_pio: bool = False) -> None:
    """Wipe all EUFI changes and restore the exact pristine ESP32 test project."""
    target_dir = target_dir.resolve()

    if target_dir.exists():
        for entry in list(target_dir.iterdir()):
            if entry.name == ".pio" and not clean_pio:
                continue
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()
    else:
        target_dir.mkdir(parents=True, exist_ok=True)

    for rel_path, content in PRISTINE_FILES.items():
        fpath = target_dir / rel_path
        fpath.parent.mkdir(parents=True, exist_ok=True)
        fpath.write_text(content, encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reset sandbox/esp32-test-project to its clean initial state."
    )
    parser.add_argument(
        "--clean-pio",
        action="store_true",
        help="Also delete PlatformIO .pio/ build cache (slower next compile, 100% clean).",
    )
    args = parser.parse_args(argv)

    reset_sandbox(SANDBOX_DIR, clean_pio=args.clean_pio)
    cache_note = "incluindo cache .pio/" if args.clean_pio else "preservando cache .pio/ (use --clean-pio para remover)"
    print(f"[OK] Projeto base ESP32 restaurado em: {SANDBOX_DIR}")
    print(f"     Estado limpo ({cache_note}). Arquivos restaurados: {len(PRISTINE_FILES)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
