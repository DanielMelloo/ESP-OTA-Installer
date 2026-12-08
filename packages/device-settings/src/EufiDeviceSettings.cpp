#include "EufiDeviceSettings.h"

#include <WiFi.h>

bool EufiDeviceSettings::begin(EufiKernel& kernel) {
    _kernel = &kernel;
    auto& st = kernel.storage();
    st.ensureSchemaVersion(NVS_NS, 1);

    String defHost = kernel.defaultHostname();
    _deviceName = st.getString(NVS_NS, "dev_name", defHost);
    _hostname = st.getString(NVS_NS, "hostname", defHost);
    _timezone = st.getString(NVS_NS, "timezone", "UTC0");

    if (!_hostname.isEmpty()) {
        WiFi.setHostname(_hostname.c_str());
    }
    return true;
}

void EufiDeviceSettings::appendOverview(JsonObject& overview) {
    JsonObject dev = overview["device"].to<JsonObject>();
    dev["name"] = _deviceName;
    dev["hostname"] = _hostname;
    dev["timezone"] = _timezone;
}

void EufiDeviceSettings::registerDashboardSection(JsonArray& sections) {
    JsonObject sec = sections.add<JsonObject>();
    sec["id"] = "settings";
    sec["title"] = "Settings";
    sec["order"] = 60;
    sec["builtin"] = true;
}

void EufiDeviceSettings::registerRoutes(EufiHttpServer& server) {
    server.on("/api/settings", HTTP_GET, [this, &server]() {
        JsonDocument doc;
        doc["ok"] = true;
        JsonObject globalObj = doc["global"].to<JsonObject>();
        globalObj["device_name"] = _deviceName;
        globalObj["hostname"] = _hostname;
        globalObj["timezone"] = _timezone;

        JsonArray moduleFields = doc["module_fields"].to<JsonArray>();
        if (_kernel) {
            for (size_t i = 0; i < _kernel->moduleCount(); ++i) {
                EufiModule* mod = _kernel->moduleAt(i);
                if (mod && mod != this) {
                    mod->registerSettings(moduleFields);
                }
            }
        }
        server.sendJson(200, doc);
    }, false);

    server.on("/api/settings", HTTP_POST, [this, &server]() {
        JsonDocument body;
        String err;
        if (!server.parseJsonBody(body, err)) {
            server.sendError(400, "invalid_json", err.c_str());
            return;
        }

        if (_kernel) {
            auto& st = _kernel->storage();
            if (body["global"].is<JsonObjectConst>()) {
                JsonObjectConst g = body["global"].as<JsonObjectConst>();
                if (g["device_name"].is<const char*>()) {
                    String v = g["device_name"].as<String>();
                    v.trim();
                    if (v.length() > 0 && v.length() <= 48) {
                        _deviceName = v;
                        st.putString(NVS_NS, "dev_name", _deviceName);
                    }
                }
                if (g["hostname"].is<const char*>()) {
                    String v = g["hostname"].as<String>();
                    v.trim();
                    if (v.length() > 0 && v.length() <= 32) {
                        _hostname = v;
                        st.putString(NVS_NS, "hostname", _hostname);
                        WiFi.setHostname(_hostname.c_str());
                    }
                }
                if (g["timezone"].is<const char*>()) {
                    String v = g["timezone"].as<String>();
                    v.trim();
                    if (v.length() > 0 && v.length() <= 48) {
                        _timezone = v;
                        st.putString(NVS_NS, "timezone", _timezone);
                    }
                }
            }

            if (body["modules"].is<JsonObjectConst>()) {
                JsonObjectConst mods = body["modules"].as<JsonObjectConst>();
                for (size_t i = 0; i < _kernel->moduleCount(); ++i) {
                    EufiModule* mod = _kernel->moduleAt(i);
                    if (mod && mod != this && mods[mod->id()].is<JsonObjectConst>()) {
                        String modErr;
                        JsonObjectConst sub = mods[mod->id()].as<JsonObjectConst>();
                        if (!mod->applySettings(sub, modErr)) {
                            server.sendError(400, "module_settings_error", modErr.c_str());
                            return;
                        }
                    }
                }
            }
        }

        JsonDocument resp;
        resp["ok"] = true;
        resp["message"] = "Settings saved.";
        server.sendJson(200, resp);
    }, true);
}
