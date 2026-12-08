# ESP32 Test Sandbox

Projeto base PlatformIO (ESP32 + Arduino) criado especificamente para testar 100% do fluxo do **ESP Universal Framework Installer**:

1. Abra o instalador desktop: `python -m installer.gui.app`
2. Clique em **Exemplo** (ou selecione esta pasta `sandbox/esp32-test-project`).
3. Teste diagnóstico, seleção de módulos, opções (PROGMEM/LittleFS, GPIO de recovery), prévia, instalação, compilação de teste, backups, desinstalação e restauração.
4. Para apagar todas as alterações e voltar ao estado limpo inicial:
   ```powershell
   .\scripts\reset_test_project.ps1
   ```
   Ou, para apagar também o cache de compilação `.pio/`:
   ```powershell
   .\scripts\reset_test_project.ps1 -CleanPio
   ```
