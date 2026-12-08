# ESP Universal Framework Installer (EUFI)

Aplicativo desktop (**PyWebView**) e CLI em Python para diagnosticar projetos embarcados existentes (ESP32 com Arduino/PlatformIO) e instalar módulos reutilizáveis de firmware de forma previsível, segura e reversível.

## Recursos Principais

- **Detecção automática**: identifica `platformio.ini`, ambientes (`[env:*]`), placa, plataforma, framework, partições OTA e arquivos existentes.
- **Diagnóstico preventivo**: verifica compatibilidade, suporte a OTA, conflitos com servidores HTTP existentes e transparência sobre `AP+STA` vs roteamento/NAT.
- **Instalação não invasiva e reversível**:
  - Todo código gerenciado vai para `lib/eufi/` — nunca sobrescreve `src/main.cpp`.
  - Alterações em `platformio.ini` usam marcadores gerenciados (`; >>> EUFI MANAGED START` / `; [eufi-managed]`).
  - Backup automático em `.eufi/backups/` antes de qualquer modificação, com restauração completa.
  - Conflitos com arquivos do usuário ou edições locais são bloqueados na prévia.
- **Módulos oficiais incluídos (`packages/`)**:
  1. `eufi-core`: Kernel modular (`begin()`/`loop()`), NVS versionado por namespace e servidor HTTP/JSON.
  2. `eufi-device-settings`: Parâmetros globais persistentes e registro extensível de configurações por módulo.
  3. `eufi-security`: Provisionamento inicial obrigatório (sem senha padrão universal), hash SHA-256 com salt em NVS, autenticação Bearer e recuperação física via GPIO.
  4. `eufi-wifi`: Busca de redes (SSID/RSSI/criptografia), conexão/desconexão e reconexão automática.
  5. `eufi-ap`: Modos `STA`, `AP` e `AP+STA` com reporte explícito sobre NAT/roteamento.
  6. `eufi-web-dashboard`: Painel web responsivo (mobile/desktop) embutido em PROGMEM gzip por padrão (com modo opcional LittleFS) e registro dinâmico de abas por módulo.
  7. `eufi-ota`: OTA HTTP autenticado com validação de cabeçalho ESP32 (`0xE9`), tamanho de partição, SHA-256 opcional e cancelamento seguro de rollback.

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
# Inspecionar e diagnosticar um projeto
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

Consulte também [docs/architecture.md](docs/architecture.md) e [docs/package-format.md](docs/package-format.md).
