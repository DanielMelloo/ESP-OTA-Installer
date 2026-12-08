#include <Arduino.h>
#include "app_config.h"

// Codigo existente do usuario — o EUFI nunca sobrescreve este arquivo.
// Para testar o firmware apos instalar os modulos pelo Installer, adicione:
//   #include <EufiFramework.h>
// e chame eufi.begin() no setup() e eufi.loop() no loop().

static unsigned long lastHeartbeatMs = 0;
static bool ledState = false;

void setup() {
    Serial.begin(115200);
    eufi.begin(); // [eufi-managed]
    pinMode(APP_LED_PIN, OUTPUT);
    digitalWrite(APP_LED_PIN, LOW);

    Serial.println();
    Serial.printf("[%s v%s] Boot concluido.\n", APP_NAME, APP_VERSION);
}

void loop() {
    eufi.loop(); // [eufi-managed]
    unsigned long now = millis();
    if (now - lastHeartbeatMs >= APP_HEARTBEAT_MS) {
        lastHeartbeatMs = now;
        ledState = !ledState;
        digitalWrite(APP_LED_PIN, ledState ? HIGH : LOW);
        Serial.printf("[%s] Heartbeat ativo | Free Heap: %u bytes\n",
                      APP_NAME, (unsigned)ESP.getFreeHeap());
    }
}
