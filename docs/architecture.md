# Arquitetura do Sistema — EUFI

## 1. Camadas do Instalador (`installer/`)

| Módulo | Responsabilidade |
|---|---|
| `installer/core/detector.py` | Analisa `platformio.ini` (múltiplos `[env:*]`, herança de `[env]`, `default_envs`) e projetos Arduino `.ino`. |
| `installer/core/diagnostics.py` | Valida matriz ESP32/Arduino, partições OTA, suporte NAT/AP+STA, conflitos de servidor web e disponibilidade do `pio`. |
| `installer/core/catalog.py` | Descobre `packages/*/manifest.json`, valida integridade SHA-256, sinaliza pacotes de terceiros e resolve dependências (ordenação topológica). |
| `installer/core/backup.py` | Gera snapshots ZIP em `.eufi/backups/` excluindo `.git`/`.pio` e executa restauração atômica protegida contra Zip Slip. |
| `installer/core/web_bundler.py` | Compila `packages/web-dashboard/web_src/` em `EufiWebAssets.h` (gzip PROGMEM) ou em `data/eufi/*.gz` (LittleFS). |
| `installer/core/engine.py` | Executa `preview_install`, `install` (idempotente com rollback automático) e `uninstall` (preservando arquivos modificados pelo usuário). |
| `installer/core/security_audit.py` | Redige senhas, tokens e cabeçalhos `Authorization` antes de gravar logs ou relatórios. |
| `installer/gui/app.py` | Ponte Python/JS para o aplicativo desktop PyWebView. |

## 2. Camadas do Firmware Embarcado (`lib/eufi/`)

- **Núcleo (`EufiKernel`, `EufiModule`)**: inicializa módulos na ordem de registro e executa `loop()` de forma cooperativa.
- **Persistência (`EufiStorage`)**: isola configurações globais (`eufi_dev`) e de cada módulo (`eufi_sec`, `eufi_wifi`, `eufi_ap`) em namespaces NVS distintos com controle de versão `_schema_ver`.
- **Segurança (`EufiSecurity`)**: injeta middleware de autenticação no `EufiHttpServer`. Sem senha padrão: o primeiro acesso exige `POST /api/security/provision` (mínimo 8 caracteres), grava hash SHA-256 iterado com salt de 128 bits gerado via hardware (`esp_fill_random`) e habilita recuperação física por GPIO configurável.
- **Painel Web Extensível (`EufiWebDashboard`)**: consulta `GET /api/dashboard/sections` para montar a navegação dinamicamente, permitindo que novos módulos registrem abas sem modificar o código do painel.
