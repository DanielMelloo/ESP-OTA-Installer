# Relatório de Baseline — Fase 0A (EUFI)

Data: 2026-12-08  
Tag de baseline: `baseline-v1.0.0-pre-hardening` (commit `c8eafb2`)  
Branch de trabalho: `hardening/phase-0a-baseline`

---

## 1. Versões do Ambiente de Baseline

| Componente | Versão Registrada |
|---|---|
| Sistema Operacional | Windows 11 (`win32`, `10.0.26300`) |
| Python | `3.12.10` (`requires-python >= 3.10`) |
| pytest | `9.1.1` |
| pywebview | `6.2.1` |
| pyserial | `3.5` |
| PyInstaller | `6.21.0` |
| PlatformIO Core | `6.2.1` (`C:\Users\Daniel\.platformio\penv\Scripts\pio.exe`) |
| Plataformas PlatformIO locais | `espressif32@53.03.13`, `espressif32@7.0.1`, `espressif32@61.04.00`, `espressif8266@4.2.1` |
| Frameworks locais | `framework-arduinoespressif32@3.1.3`, `framework-arduinoespressif32-libs@5.3.0`, `framework-arduinoespressif8266@3.30102.0` |
| Biblioteca C++ padrão | `bblanchon/ArduinoJson@^7.2.0` (resolvida para `7.4.3`) |

---

## 2. Pontos de Entrada do Sistema

- **CLI**: `installer/cli.py` (entry point `eufi` em `pyproject.toml`, subcomandos `inspect`, `diagnose`, `modules`, `preview`, `install`, `uninstall`, `backups`, `restore`, `prune-backups`, `gui`).
- **GUI Desktop (PyWebView)**: `installer/gui/app.py` (entry point `eufi-gui`) + frontend `installer/gui/web/{index.html,styles.css,app.js}`.
- **Launcher Empacotado (PyInstaller)**: `installer/launcher.py` + `eufi.spec` + `scripts/build_portable_exe.ps1` (gera `dist/EUFI-Installer.exe`, suporta `--self-test` e `--cli`).
- **Engine Central**: `installer/core/engine.py` (`InstallerEngine`: `preview_install`, `install`, `uninstall`).
- **Catálogo de Pacotes**: `installer/core/catalog.py` (`ModuleCatalog`: carrega `packages/*/manifest.json`).

---

## 3. Matriz Arquivo → Responsabilidade → Testes Existentes

| Arquivo | Responsabilidade Atual | Testes Existentes |
|---|---|---|
| `installer/core/detector.py` | Parse de `platformio.ini` (`[env]`, `[env:*]`, `default_envs`), `.ino`, fallback de detecção em `lib/eufi/`, heurística de `board_family`. | `tests/test_detector_and_diagnostics.py`, `tests/test_lock_and_incremental.py`, `tests/test_baseline_fixtures.py` |
| `installer/core/diagnostics.py` | Compatibilidade global ESP32/Arduino, checagem básica de partições OTA (blacklist), transparência NAT/AP+STA, conflito de WebServer, lock de arquivo, CLI `pio`. | `tests/test_detector_and_diagnostics.py`, `tests/test_lock_and_incremental.py`, `tests/test_baseline_fixtures.py` |
| `installer/core/catalog.py` | Descoberta de `packages/*/manifest.json`, validação básica de checksums/trust_level, checagem de compatibilidade e ordenação topológica de dependências. | `tests/test_catalog_and_web_bundler.py` |
| `installer/core/engine.py` | Preview dry-run, instalação idempotente com backup e rollback, desinstalação preservando edições, geração de `library.json`/`EufiConfig.h`/`EufiFramework.*`, patch em `platformio.ini` e `src/main.cpp`. | `tests/test_install_uninstall_backup.py`, `tests/test_lock_and_incremental.py`, `tests/test_baseline_fixtures.py` |
| `installer/core/backup.py` | Criação de ZIP em `.eufi/backups/`, listagem, exclusão, poda (`prune_backups`) e restauração (`restore_backup`). | `tests/test_install_uninstall_backup.py`, `tests/test_baseline_fixtures.py` |
| `installer/core/source_patcher.py` | Injeção e remoção não destrutiva de `#include <EufiFramework.h>`, `eufi.begin()` e `eufi.loop()` ignorando comentários `//` e `/* */`. | `tests/test_source_patcher_and_devices.py`, `tests/test_install_uninstall_backup.py` |
| `installer/core/file_lock.py` | Verificação prévia de somente-leitura e lock exclusivo Win32 (`CreateFileW`) / POSIX. | `tests/test_lock_and_incremental.py` |
| `installer/core/web_bundler.py` | Minificação leve + gzip de `web_src/` para `EufiWebAssets.h` (PROGMEM) e `data/eufi/*.gz` (LittleFS). | `tests/test_catalog_and_web_bundler.py` |
| `installer/core/security_audit.py` | Redação de senhas/tokens/Authorization em texto/JSON e cálculo SHA-256. | `tests/test_security_cli_gui.py` |
| `installer/core/platformio_runner.py` | Descoberta de `pio`, sanitização de ambiente PyInstaller (`clean_subprocess_env`) e `run_build_test` com streaming e cancelamento. | Coberto indiretamente; **sem testes unitários dedicados com mocks**. |
| `installer/core/device_manager.py` | Listagem de portas COM/ESP, `StreamingPioRunner`, `SerialMonitorSession`, `diagnose_hardware_error`. | `tests/test_source_patcher_and_devices.py` |
| `installer/core/paths.py` | Resolução de caminhos compatível com dev e PyInstaller (`_MEIPASS`). | Coberto indiretamente via `--self-test` e testes gerais. |
| `installer/cli.py` | Subcomandos CLI e saída legível / `--json`. | `tests/test_security_cli_gui.py`, `tests/test_baseline_fixtures.py` |
| `installer/gui/app.py` | Ponte Python↔JS (`DesktopApi`) para PyWebView. | `tests/test_security_cli_gui.py`, `tests/test_source_patcher_and_devices.py` |
| `installer/models/*.py` | Dataclasses `ProjectInfo`, `DiagnosticReport`, `ModuleManifest`, `InstallPlan`, `ProjectState`, `BackupRecord`, `OperationReport`. | Cobertos indiretamente pelos testes de engine/detector/catalog. |
| `packages/*` (8 pacotes oficiais) | `eufi-core`, `eufi-device-settings`, `eufi-security`, `eufi-wifi`, `eufi-ap`, `eufi-nat-router`, `eufi-web-dashboard`, `eufi-ota`. | Carregamento/dependências em `test_catalog_and_web_bundler.py`; compilação real validada via PlatformIO em `examples/esp32-pio-sample` e `sandbox/esp32-test-project`. |

---

## 4. Como os Pacotes e Manifests são Carregados Hoje

- `ModuleCatalog.reload()` varre `packages/*/manifest.json`.
- `_parse_manifest()` exige `id`, `name`, `version`, lê `compatibility`, `dependencies`, `files`, `web`, `options`, `cpp` e `checksums`.
- `trust_level == "official"` marca `verified = True` automaticamente (sem assinatura criptográfica); se `checksums` estiver presente, compara SHA-256 local.
- **Lacunas identificadas no baseline (a tratar nas Fases 1–5)**:
  - `catalog.py` não confina `fspec.source` à pasta do pacote.
  - `engine.py` não confina `fspec.target` nem caminhos lidos de `.eufi/state.json` à raiz do projeto.
  - `backup.py` usa `str(target).startswith(str(root))` para validar membros do ZIP e apaga arquivos antes de extrair para staging.
  - Escritas de arquivos e `state.json` ainda não usam gravação atômica (`temp` + `os.replace()`).
  - `min_flash_mb` é lido no manifesto mas ainda não é aplicado na checagem de compatibilidade.
  - `detector.py` não resolve `extends` nem interpolação `${section.key}` do PlatformIO (ver fixture `tests/fixtures/pio_esp32c3_extends`).

---

## 5. Resultado da Suíte de Testes no Baseline

- **Falhas pré-existentes**: **0** (todas as **25/25** verificações anteriores passaram em `3.34s`).
- **Fixtures adicionadas na Fase 0A** (`tests/fixtures/`):
  - `pio_esp32dev_arduino`
  - `pio_esp32s3_multi_env`
  - `pio_esp32c3_extends`
  - `pio_esp32_no_ota`
  - `pio_esp8266_arduino`
  - `pio_unknown_board`
- **Separação de marcadores pytest** (`pyproject.toml`): `unit`, `integration`, `pio`, `hardware`.

---

## 6. Mapa de Testes Ausentes por Fase do Plano

| Fase | Testes Ausentes a Criar na Respectiva Fase |
|---|---|
| **Fase 1A** | Path traversal (`../`), caminho absoluto POSIX/Windows (`C:\...`), UNC (`\\server\share`), symlink escapando da raiz, espaços/Unicode/separadores mistos, `state.json` adulterado tentando apagar arquivo externo. |
| **Fase 1B** | ZIP truncado, ZIP com `../`, ZIP com caminho absoluto, ZIP com symlink, staging temporário, snapshot pré-restore e rollback em falha de extração/efetivação. |
| **Fase 1C** | Escrita atômica com falha simulada antes/depois do `os.replace()`, `state.json` vazio/truncado/JSON inválido/schema antigo e migração com backup. |
| **Fase 2A–2C** | Estados `COMPATIVEL`/`INCOMPATIVEL`/`DESCONHECIDO` por módulo, `min_flash_mb` (abaixo/limite/acima), bloqueio de módulo incompatível em projeto globalmente compatível, resolução `extends`/`pio project config`, parser real de CSV de partições OTA (válido, sem 2 apps, sem `otadata`, malformado, sobreposto). |
| **Fase 3A–3C** | Contrato unificado de erro por código, `operation_id`/`diagnostic_id`, exit codes CLI, `--verbose`, tratamento de `state.json` corrompido (`.corrupt`), erro inesperado sem derrubar GUI. |
| **Fase 4A** | Journal em `.eufi/operations/`, interrupção artificial em cada etapa, detecção de operação incompleta ao reabrir, separação explícita de `install_status` e `build_status`. |
| **Fase 5A–5C** | `eufi doctor`, schema/versão de manifest, ciclos de dependência, opções fora de faixa, invalidação de preview após mudança concorrente. |
| **Fase 7** | Edge cases do `source_patcher` (raw strings, macros, namespaces, múltiplos `setup`/`loop`, código malformado, CRLF/LF, UTF-8 com BOM). |
