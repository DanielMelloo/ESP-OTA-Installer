#include "EufiCore.h"

#include <WiFi.h>
#include <esp_system.h>

EufiKernel::EufiKernel() : _server(EUFI_HTTP_PORT) {}

bool EufiKernel::registerModule(EufiModule* module) {
    if (!module || _moduleCount >= MAX_MODULES) {
        return false;
    }
    if (findModule(module->id()) != nullptr) {
        return false;
    }
    _modules[_moduleCount++] = module;
    return true;
}

EufiModule* EufiKernel::findModule(const char* id) const {
    if (!id) {
        return nullptr;
    }
    for (size_t i = 0; i < _moduleCount; ++i) {
        if (strcmp(_modules[i]->id(), id) == 0) {
            return _modules[i];
        }
    }
    return nullptr;
}

String EufiKernel::chipIdHex() const {
    uint64_t mac = ESP.getEfuseMac();
    char buf[13];
    snprintf(buf, sizeof(buf), "%06X", (uint32_t)(mac & 0xFFFFFF));
    return String(buf);
}

String EufiKernel::defaultHostname() const {
    return String(EUFI_DEFAULT_HOSTNAME_PREFIX) + "-" + chipIdHex();
}

void EufiKernel::scheduleReboot(uint32_t delayMs) {
    _rebootPending = true;
    _rebootAtMs = millis() + delayMs;
}

bool EufiKernel::begin() {
    _storage.ensureSchemaVersion("eufi_core", 1);

    for (size_t i = 0; i < _moduleCount; ++i) {
        _modules[i]->begin(*this);
    }

    registerCoreRoutes();

    for (size_t i = 0; i < _moduleCount; ++i) {
        _modules[i]->registerRoutes(_server);
    }

    _server.begin();
    Serial.printf("[EUFI] Kernel started on port %u with %u module(s)\n",
                  (unsigned)EUFI_HTTP_PORT, (unsigned)_moduleCount);
    return true;
}

void EufiKernel::loop() {
    _server.handleClient();

    for (size_t i = 0; i < _moduleCount; ++i) {
        _modules[i]->loop(*this);
    }

    if (_rebootPending && (int32_t)(millis() - _rebootAtMs) >= 0) {
        _rebootPending = false;
        Serial.println("[EUFI] Rebooting device...");
        delay(50);
        ESP.restart();
    }
}

void EufiKernel::registerCoreRoutes() {
    _server.on("/api/system/overview", HTTP_GET, [this]() {
        JsonDocument doc;
        doc["ok"] = true;
        doc["framework_version"] = EUFI_FRAMEWORK_VERSION;
        doc["chip_model"] = ESP.getChipModel();
        doc["chip_cores"] = ESP.getChipCores();
        doc["cpu_freq_mhz"] = ESP.getCpuFreqMHz();
        doc["flash_size_bytes"] = ESP.getFlashChipSize();
        doc["free_heap_bytes"] = ESP.getFreeHeap();
        doc["uptime_sec"] = millis() / 1000UL;
        doc["sdk_version"] = ESP.getSdkVersion();
        doc["chip_id"] = chipIdHex();

        JsonArray mods = doc["modules"].to<JsonArray>();
        JsonObject details = doc["module_status"].to<JsonObject>();
        for (size_t i = 0; i < _moduleCount; ++i) {
            JsonObject m = mods.add<JsonObject>();
            m["id"] = _modules[i]->id();
            m["name"] = _modules[i]->name();
            m["version"] = _modules[i]->version();
            _modules[i]->appendOverview(details);
        }

        _server.sendJson(200, doc);
    }, false);

    _server.on("/api/dashboard/sections", HTTP_GET, [this]() {
        JsonDocument doc;
        doc["ok"] = true;
        JsonArray sections = doc["sections"].to<JsonArray>();

        JsonObject overviewSec = sections.add<JsonObject>();
        overviewSec["id"] = "overview";
        overviewSec["title"] = "Overview";
        overviewSec["order"] = 10;
        overviewSec["builtin"] = true;

        for (size_t i = 0; i < _moduleCount; ++i) {
            _modules[i]->registerDashboardSection(sections);
        }

        _server.sendJson(200, doc);
    }, false);

    _server.on("/api/system/reboot", HTTP_POST, [this]() {
        JsonDocument doc;
        doc["ok"] = true;
        doc["message"] = "Device reboot scheduled.";
        _server.sendJson(200, doc);
        scheduleReboot(800);
    }, true);
}
