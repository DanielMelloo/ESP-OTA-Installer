# ESP Universal Framework Installer (EUFI)

Aplicativo desktop (**PyWebView**) e CLI em Python para diagnosticar projetos embarcados existentes (ESP32 com Arduino/PlatformIO) e instalar módulos reutilizáveis de firmware de forma previsível, segura e reversível.

## Recursos Principais

- **Detecção automática e compatibilidade em 3 estados**: identifica `platformio.ini` (com suporte a `extends`, interpolação `${...}` e fallback `pio project config`), registro oficial de Board IDs com nível de confiança, parser real de CSV de partições OTA e avaliação por módulo em 3 estados (`compatível`, `incompatível`, `desconhecido`).
- **Diagnóstico preventivo e `eufi doctor`**: verifica compatibilidade por módulo, saúde do ambiente/projeto (`eufi doctor`), operações interrompidas (`.eufi/operations/`), suporte real a OTA, conflitos com servidores HTTP existentes e transparência sobre `AP+STA` vs roteamento/NAT.
- **Instalação segura, atômica e reversível**:
  - Todo código gerenciado vai para `lib/eufi/` — nunca sobrescreve `src/main.cpp` (patcher C++ consciente de BOM UTF-8, CRLF/LF, raw strings, escopos e ambiguidade `#ifdef`).
  - Confinamento estrito de caminhos (`resolve_inside`), escritas atômicas (`temp` + `fsync` + `os.replace`), validação estrita de `.eufi/state.json` e invalidação de plano em edições concorrentes.
  - Backup ZIP com integridade SHA-256 em `.eufi/backups/`, restauração em staging temporário com snapshot pré-restauração e rollback automático.
  - Contrato unificado de erros (`EufiError`), logs redigidos sem segredos em `.eufi/logs/` e journal transacional em `.eufi/operations/`.
- **Módulos oficiais incluídos (`packages/`)**:
  1. `eufi-core`: Kernel modular (`begin()`/`loop()`), NVS versionado por namespace e servidor HTTP/JSON.
  2. `eufi-device-settings`: Parâmetros globais persistentes e registro extensível de configurações por módulo.
  3. `eufi-security`: Provisionamento inicial obrigatório (sem senha padrão universal), hash SHA-256 com salt em NVS, autenticação Bearer e recuperação física via GPIO.
  4. `eufi-wifi`: Busca de redes (SSID/RSSI/criptografia), conexão/desconexão e reconexão automática.
  5. `eufi-ap`: Modos `STA`, `AP` e `AP+STA` com reporte explícito sobre NAT/roteamento.
  6. `eufi-nat-router`: Roteamento IPv4 NAT/NAPT entre STA e AP com ativação reversível do SDK Arduino-ESP32 3.x (`pioarduino`).
  7. `eufi-web-dashboard`: Painel web responsivo (mobile/desktop) embutido em PROGMEM gzip por padrão (com modo opcional LittleFS) e registro dinâmico de abas por módulo.
  8. `eufi-ota`: OTA HTTP autenticado com validação de cabeçalho ESP32 (`0xE9`), tamanho de partição, SHA-256 opcional e cancelamento seguro de rollback.

## Instalação e Uso

```powershell
# Instalar dependências (PyWebView + pytest para testes)
pip install -e ".[dev]"

# Abrir interface desktop (PyWebView)
python -m installer.gui.app
# ou, se scripts estiverem no PATH:
eufi-gui
```

### Uso via CLI

```powershell
# Verificar saúde do ambiente e de um projeto (Python, PlatformIO, catálogo, estado)
python -m installer.cli doctor "examples/esp32-pio-sample"

# Inspecionar e diagnosticar um projeto (use --verbose para detalhes técnicos em erro)
python -m installer.cli inspect "examples/esp32-pio-sample"
python -m installer.cli diagnose "examples/esp32-pio-sample"

# Listar módulos do catálogo
python -m installer.cli modules

# Prévia das alterações (dry-run)
python -m installer.cli preview "examples/esp32-pio-sample" -m eufi-wifi eufi-ap eufi-web-dashboard eufi-ota

# Instalar (cria backup automático antes)
python -m installer.cli install "examples/esp32-pio-sample" -m eufi-wifi eufi-ap eufi-web-dashboard eufi-ota

# Modo LittleFS opcional para o Web Dashboard
python -m installer.cli install "examples/esp32-pio-sample" -m eufi-web-dashboard --opt eufi-web-dashboard.storage_mode=littlefs

# Listar backups e restaurar
python -m installer.cli backups "examples/esp32-pio-sample"
python -m installer.cli restore "examples/esp32-pio-sample" <BACKUP_ID>
```

### Integração no `src/main.cpp` do ESP32

```cpp
#include <Arduino.h>
#include <EufiFramework.h>

void setup() {
    Serial.begin(115200);
    eufi.begin();
}

void loop() {
    eufi.loop();
}
```

## Testes Automatizados

```powershell
pytest -v
```

Consulte também [docs/architecture.md](docs/architecture.md), [docs/package-format.md](docs/package-format.md), [docs/baseline-report.md](docs/baseline-report.md) e [docs/hardening-summary.md](docs/hardening-summary.md).
