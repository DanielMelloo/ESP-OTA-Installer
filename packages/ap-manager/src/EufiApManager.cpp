#include "EufiApManager.h"

#include <WiFi.h>

bool EufiApManager::isNatRoutingSupported() {
#if (defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3) || (defined(IP_NAPT) && IP_NAPT)
    return true;
#else
    return false;
#endif
}

String EufiApManager::modeToString(int wifiMode) {
    switch (wifiMode) {
        case WIFI_MODE_STA: return "sta";
        case WIFI_MODE_AP: return "ap";
        case WIFI_MODE_APSTA: return "ap_sta";
        default: return "off";
    }
}

bool EufiApManager::begin(EufiKernel& kernel) {
    _kernel = &kernel;
    auto& st = kernel.storage();
    st.ensureSchemaVersion(NVS_NS, 1);

    String defaultSsid = "EUFI-" + kernel.chipIdHex();
    _apSsid = st.getString(NVS_NS, "ssid", defaultSsid);
    String savedPass = st.getString(NVS_NS, "pass", "");
    _hasApPassword = savedPass.length() >= 8;
    _channel = st.getInt(NVS_NS, "channel", EUFI_AP_DEFAULT_CHANNEL);
    _hidden = st.getBool(NVS_NS, "hidden", false);
    _configuredMode = st.getString(NVS_NS, "mode", "ap_sta");

    applyModeAndAp(_configuredMode, _apSsid, savedPass, _channel, _hidden, false);
    return true;
}

bool EufiApManager::applyModeAndAp(
    const String& mode,
    const String& ssid,
    const String& password,
    int channel,
    bool hidden,
    bool persist
) {
    if (mode != "sta" && mode != "ap" && mode != "ap_sta") {
        return false;
    }
    if (!password.isEmpty() && password.length() < 8) {
        return false;
    }
    if (channel < 1 || channel > 13) {
        channel = EUFI_AP_DEFAULT_CHANNEL;
    }

    _configuredMode = mode;
    if (!ssid.isEmpty()) {
        _apSsid = ssid;
    }
    _channel = channel;
    _hidden = hidden;
    _hasApPassword = password.length() >= 8;

    if (mode == "sta") {
        WiFi.softAPdisconnect(true);
        WiFi.mode(WIFI_STA);
    } else if (mode == "ap") {
        WiFi.mode(WIFI_AP);
        WiFi.softAPConfig(IPAddress(192, 168, 4, 1), IPAddress(192, 168, 4, 1), IPAddress(255, 255, 255, 0));
        WiFi.softAP(
            _apSsid.c_str(),
            _hasApPassword ? password.c_str() : nullptr,
            _channel,
            _hidden ? 1 : 0,
            EUFI_AP_MAX_CONNECTIONS
        );
    } else {
        WiFi.mode(WIFI_AP_STA);
        WiFi.softAPConfig(IPAddress(192, 168, 4, 1), IPAddress(192, 168, 4, 1), IPAddress(255, 255, 255, 0));
        WiFi.softAP(
            _apSsid.c_str(),
            _hasApPassword ? password.c_str() : nullptr,
            _channel,
            _hidden ? 1 : 0,
            EUFI_AP_MAX_CONNECTIONS
        );
    }

    if (persist && _kernel) {
        auto& st = _kernel->storage();
        st.putString(NVS_NS, "mode", _configuredMode);
        st.putString(NVS_NS, "ssid", _apSsid);
        st.putString(NVS_NS, "pass", password);
        st.putInt(NVS_NS, "channel", _channel);
        st.putBool(NVS_NS, "hidden", _hidden);
    }

    Serial.printf("[EUFI][AP] Mode=%s SSID='%s' IP=%s\n",
                  _configuredMode.c_str(),
                  _apSsid.c_str(),
                  WiFi.softAPIP().toString().c_str());
    return true;
}

void EufiApManager::appendOverview(JsonObject& overview) {
    JsonObject ap = overview["ap"].to<JsonObject>();
    wifi_mode_t m = WiFi.getMode();
    bool active = (m == WIFI_MODE_AP || m == WIFI_MODE_APSTA);
    ap["active"] = active;
    ap["mode"] = modeToString(m);
    ap["ssid"] = _apSsid;
    ap["ip"] = active ? WiFi.softAPIP().toString() : "";
    ap["clients"] = active ? WiFi.softAPgetStationNum() : 0;
    ap["nat_routing_supported"] = isNatRoutingSupported();
}

void EufiApManager::registerDashboardSection(JsonArray& sections) {
    JsonObject sec = sections.add<JsonObject>();
    sec["id"] = "ap";
    sec["title"] = "Access Point";
    sec["order"] = 30;
    sec["builtin"] = true;
}

void EufiApManager::registerRoutes(EufiHttpServer& server) {
    server.on("/api/ap/status", HTTP_GET, [this, &server]() {
        JsonDocument doc;
        wifi_mode_t m = WiFi.getMode();
        bool active = (m == WIFI_MODE_AP || m == WIFI_MODE_APSTA);
        doc["ok"] = true;
        doc["active"] = active;
        doc["mode"] = modeToString(m);
        doc["configured_mode"] = _configuredMode;
        doc["ssid"] = _apSsid;
        doc["ip"] = active ? WiFi.softAPIP().toString() : "";
        doc["clients"] = active ? WiFi.softAPgetStationNum() : 0;
        doc["channel"] = _channel;
        doc["hidden"] = _hidden;
        doc["has_password"] = _hasApPassword;
        doc["nat_routing_supported"] = isNatRoutingSupported();
        doc["routing_note"] = isNatRoutingSupported()
            ? "lwIP IP_NAPT compiled in; routing may be configured separately."
            : "AP+STA mode does not route internet traffic between interfaces. NAT/forwarding requires lwIP IP_NAPT support.";
        server.sendJson(200, doc);
    }, false);

    server.on("/api/ap/config", HTTP_POST, [this, &server]() {
        JsonDocument body;
        String err;
        if (!server.parseJsonBody(body, err)) {
            server.sendError(400, "invalid_json", err.c_str());
            return;
        }
        String mode = body["mode"] | _configuredMode;
        String ssid = body["ssid"] | _apSsid;
        bool updatePassword = body["password"].is<const char*>();
        String password = updatePassword
            ? body["password"].as<String>()
            : (_kernel ? _kernel->storage().getString(NVS_NS, "pass", "") : "");
        int channel = body["channel"] | _channel;
        bool hidden = body["hidden"] | _hidden;

        if (ssid.isEmpty() || ssid.length() > 32) {
            server.sendError(400, "invalid_ssid", "AP SSID must be 1..32 characters.");
            return;
        }
        if (!password.isEmpty() && password.length() < 8) {
            server.sendError(400, "invalid_password", "WPA2 AP password must be empty (open) or at least 8 characters.");
            return;
        }
        if (!applyModeAndAp(mode, ssid, password, channel, hidden, true)) {
            server.sendError(400, "invalid_config", "Invalid mode or AP configuration.");
            return;
        }

        JsonDocument resp;
        resp["ok"] = true;
        resp["message"] = "Access Point configuration updated.";
        resp["mode"] = _configuredMode;
        resp["ssid"] = _apSsid;
        server.sendJson(200, resp);
    }, true);
}
