# Relatório de Evolução Pós-Hardening — EUFI

Data: 2026-12-08  
Tag de baseline: `baseline-v1.0.0-pre-hardening` (`c8eafb2`)  
Branch de hardening: `hardening/phase-0a-baseline`

---

## 1. Resumo Comparativo (Baseline vs. Pós-Hardening)

| Métrica | Baseline (Fase 0A) | Pós-Hardening (Fase 6) |
|---|---|---|
| Testes automatizados (`pytest`) | 32 passed | **178 passed, 1 skipped*** |
| Confinamento de caminhos (`resolve_inside`) | Parcial (`startswith`) | Centralizado em `catalog`, `engine`, `backup`, `partitions`, `logs`, `journal` |
| Escrita atômica (`temp` + `fsync` + `os.replace`) | Ausente | Aplicada a arquivos, `state.json`, backups, logs e journal |
| Compatibilidade por módulo | Binária global | **3 estados** (`compatible` / `incompatible` / `unknown`) + `min_flash_mb` + `required_capabilities` |
| Detecção de placa & PlatformIO | Heurística simples | Registro oficial `KNOWN_BOARDS` (confiança `high`/`low`/`none`), `extends`, `${...}`, fallback `pio project config` |
| Validação de partições OTA | Blacklist textual | Parser real de CSV (offsets, sobreposição, `otadata`, >= 2 slots OTA, flash física) |
| Erros & Logs | `str(exc)` | `EufiError` unificado, `.eufi/logs/` redigido, CLI `--verbose`, UX estruturada na GUI |
| Recuperação & Journal | Rollback básico | Política explícita de recuperação segura + journal transacional `.eufi/operations/` + `install_status` vs `build_status` |
| Saúde & Catálogo | Ausente | `eufi doctor`, `validate_catalog()`, `plan_fingerprint` contra edição concorrente |
| Patcher C++ & CI | Comentários básicos | BOM UTF-8, CRLF/LF, C++11 raw strings, escopo top-level, `PATCH_AMBIGUOUS`, CI Windows + Linux |

*\*O único teste `skipped` no Windows sem privilégio de symlink (`test_resolve_inside_rejects_symlink_pointing_outside_root`) é coberto pela versão simulada no Windows e roda nativamente em `ubuntu-latest` no CI.*

---

## 2. Fases Executadas

| Fase | Commit | Principais Entregas |
|---|---|---|
| **0A** | `fe4f9f1` | Baseline tag, `docs/baseline-report.md`, marcadores `pytest` (`unit`/`integration`/`pio`/`hardware`), 6 fixtures isoladas. |
| **1A** | `8a1b086` | `PathValidationError`, `validate_relative_path`, `resolve_inside` em `installer/core/paths.py`. |
| **1B** | `19422e1` | Integridade ZIP (`testzip`, `archive_sha256`, rejeição de symlinks/duplicatas), staging temporário e snapshot pré-restauração com rollback. |
| **1C** | `57587bd` | `atomic_io.py` (`fsync` + `os.replace`) e validação/migração estrita de `.eufi/state.json` (`StateError`, `inspect_project_state`). |
| **2A** | `e2abc7c` | Compatibilidade em 3 estados por módulo, `min_flash_mb`, `min_app_partition_kb`, `required_capabilities`, `exclude_boards`. |
| **2B** | `74e5eb4` | `KNOWN_BOARDS`, confiança de detecção, `extends`/interpolação `${...}`, fallback `pio project config`, perfil separado ESP8266. |
| **2C** | `7edb49a` | `installer/core/partitions.py`: parser real de CSV de partições e validação OTA em 3 estados. |
| **3A** | `bb11680` | `installer/models/errors.py`, `installer/core/operation_logger.py`, CLI `--verbose` e respostas estruturadas na GUI. |
| **3B** | `5933816` | `installer/core/recovery.py` (política de recuperação automática segura + retry limitado) e UX estruturada de erros em `app.js`. |
| **4A** | `f5bb7fe` | `installer/core/journal.py`, detecção de operações interrompidas (`OP_INCOMPLETE_DETECTED`) e separação `install_status` vs `build_status`. |
| **5A** | `8221368` | `installer/core/doctor.py`, CLI `eufi doctor` e `DesktopApi.run_health_check()`. |
| **5B** | `fc27eda` | Validação estrita de manifestos/grafo (`validate_catalog`) e `plan_fingerprint` contra edições concorrentes. |
| **6** | `3c58882` | Hardening C++ do `source_patcher.py` (BOM, CRLF/LF, raw strings, escopos, `PATCH_AMBIGUOUS`) e `.github/workflows/ci.yml`. |

---

## 3. Limitações Conhecidas e Próximos Passos Futuros

- **Assinatura criptográfica de pacotes de terceiros**: hoje pacotes oficiais são verificados por `trust_level` + SHA-256 local; suporte a assinatura Ed25519 pode ser adicionado futuramente sem alterar o formato base.
- **Macros C++ complexas no `source_patcher`**: macros que expandem o próprio cabeçalho de `setup()`/`loop()` emitem aviso para integração manual segura.
- **Matriz de hardware físico**: testes com placas físicas (ESP32-S2/S3/C3/C6/H2) continuam separados pelo marcador `@pytest.mark.hardware`.
