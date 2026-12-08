#include <Arduino.h>

// Existing user application code — EUFI will NEVER overwrite this file.
// After installing EUFI modules, add:
//   #include <EufiFramework.h>
// and call eufi.begin() in setup() and eufi.loop() in loop().

void setup() {
    Serial.begin(115200);
    Serial.println("User ESP32 application booted.");
}

void loop() {
    delay(1000);
}
