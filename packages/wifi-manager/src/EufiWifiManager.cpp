#include "EufiWifiManager.h"

#include <WiFi.h>

const char* EufiWifiManager::authModeName(uint8_t authMode) {
    switch (authMode) {
        case WIFI_AUTH_OPEN: return "OPEN";
        case WIFI_AUTH_WEP: return "WEP";
        case WIFI_AUTH_WPA_PSK: return "WPA";
        case WIFI_AUTH_WPA2_PSK: return "WPA2";
        case WIFI_AUTH_WPA_WPA2_PSK: return "WPA/WPA2";
        case WIFI_AUTH_WPA3_PSK: return "WPA3";
        case WIFI_AUTH_WPA2_WPA3_PSK: return "WPA2/WPA3";
        default: return "UNKNOWN";
    }
}

const char* EufiWifiManager::wifiStatusName(int status) {
    switch (status) {
        case WL_CONNECTED: return "connected";
        case WL_NO_SSID_AVAIL: return "ssid_not_found";
        case WL_CONNECT_FAILED: return "connect_failed";
        case WL_CONNECTION_LOST: return "connection_lost";
        case WL_DISCONNECTED: return "disconnected";
        case WL_IDLE_STATUS: return "idle";
        default: return "unknown";
    }
}

bool EufiWifiManager::begin(EufiKernel& kernel) {
    _kernel = &kernel;
    auto& st = kernel.storage();
    st.ensureSchemaVersion(NVS_NS, 1);

    _savedSsid = st.getString(NVS_NS, "ssid", "");
    String savedPass = st.getString(NVS_NS, "pass", "");
    _hasSavedPassword = !savedPass.isEmpty();
    _autoConnect = st.getBool(NVS_NS, "auto_conn", true);

    WiFi.persistent(false);
    if (WiFi.getMode() == WIFI_MODE_NULL) {
        WiFi.mode(WIFI_STA);
    }

    if (_autoConnect && !_savedSsid.isEmpty()) {
        Serial.printf("[EUFI][WiFi] Connecting to saved SSID '%s'...\n", _savedSsid.c_str());
        WiFi.begin(_savedSsid.c_str(), savedPass.c_str());
        _lastReconnectAttemptMs = millis();
    }
    return true;
}

void EufiWifiManager::loop(EufiKernel& kernel) {
    (void)kernel;
    if (!_autoConnect || _savedSsid.isEmpty()) {
        return;
    }
    wifi_mode_t mode = WiFi.getMode();
    if (mode != WIFI_MODE_STA && mode != WIFI_MODE_APSTA) {
        return;
    }
    if (WiFi.status() != WL_CONNECTED && (millis() - _lastReconnectAttemptMs) >= RECONNECT_INTERVAL_MS) {
        _lastReconnectAttemptMs = millis();
        String savedPass = _kernel ? _kernel->storage().getString(NVS_NS, "pass", "") : "";
        WiFi.begin(_savedSsid.c_str(), savedPass.c_str());
    }
}

bool EufiWifiManager::connect(const String& ssid, const String& password, bool persist) {
    if (ssid.isEmpty() || ssid.length() > 32) {
        return false;
    }
    wifi_mode_t current = WiFi.getMode();
    if (current == WIFI_MODE_AP) {
        WiFi.mode(WIFI_AP_STA);
    } else if (current == WIFI_MODE_NULL) {
        WiFi.mode(WIFI_STA);
    }

    if (persist && _kernel) {
        auto& st = _kernel->storage();
        st.putString(NVS_NS, "ssid", ssid);
        st.putString(NVS_NS, "pass", password);
        st.putBool(NVS_NS, "auto_conn", true);
        _savedSsid = ssid;
        _hasSavedPassword = !password.isEmpty();
        _autoConnect = true;
    }

    WiFi.begin(ssid.c_str(), password.c_str());
    _lastReconnectAttemptMs = millis();
    Serial.printf("[EUFI][WiFi] Connection initiated for SSID '%s'\n", ssid.c_str());
    return true;
}

void EufiWifiManager::disconnect(bool forgetSaved) {
    WiFi.disconnect(false);
    if (forgetSaved && _kernel) {
        auto& st = _kernel->storage();
        st.removeKey(NVS_NS, "ssid");
        st.removeKey(NVS_NS, "pass");
        st.putBool(NVS_NS, "auto_conn", false);
        _savedSsid = "";
        _hasSavedPassword = false;
        _autoConnect = false;
    }
}

void EufiWifiManager::appendOverview(JsonObject& overview) {
    JsonObject wf = overview["wifi"].to<JsonObject>();
    bool connected = (WiFi.status() == WL_CONNECTED);
    wf["connected"] = connected;
    wf["status"] = wifiStatusName(WiFi.status());
    wf["ssid"] = connected ? WiFi.SSID() : _savedSsid;
    wf["ip"] = connected ? WiFi.localIP().toString() : "";
    wf["rssi"] = connected ? WiFi.RSSI() : 0;
    wf["mac"] = WiFi.macAddress();
}

void EufiWifiManager::registerDashboardSection(JsonArray& sections) {
    JsonObject sec = sections.add<JsonObject>();
    sec["id"] = "wifi";
    sec["title"] = "Wi-Fi";
    sec["order"] = 20;
    sec["builtin"] = true;
}

void EufiWifiManager::registerRoutes(EufiHttpServer& server) {
    server.on("/api/wifi/status", HTTP_GET, [this, &server]() {
        JsonDocument doc;
        bool connected = (WiFi.status() == WL_CONNECTED);
        doc["ok"] = true;
        doc["connected"] = connected;
        doc["status"] = wifiStatusName(WiFi.status());
        doc["ssid"] = connected ? WiFi.SSID() : "";
        doc["ip"] = connected ? WiFi.localIP().toString() : "";
        doc["gateway"] = connected ? WiFi.gatewayIP().toString() : "";
        doc["rssi"] = connected ? WiFi.RSSI() : 0;
        doc["mac"] = WiFi.macAddress();
        doc["saved_ssid"] = _savedSsid;
        doc["has_saved_password"] = _hasSavedPassword;
        doc["auto_connect"] = _autoConnect;
        server.sendJson(200, doc);
    }, false);

    server.on("/api/wifi/scan", HTTP_GET, [&server]() {
        int count = WiFi.scanNetworks(false, false);
        JsonDocument doc;
        doc["ok"] = true;
        JsonArray nets = doc["networks"].to<JsonArray>();
        for (int i = 0; i < count; ++i) {
            JsonObject n = nets.add<JsonObject>();
            n["ssid"] = WiFi.SSID(i);
            n["rssi"] = WiFi.RSSI(i);
            n["channel"] = WiFi.channel(i);
            n["encryption"] = authModeName(WiFi.encryptionType(i));
            n["open"] = (WiFi.encryptionType(i) == WIFI_AUTH_OPEN);
        }
        WiFi.scanDelete();
        server.sendJson(200, doc);
    }, false);

    server.on("/api/wifi/connect", HTTP_POST, [this, &server]() {
        JsonDocument body;
        String err;
        if (!server.parseJsonBody(body, err)) {
            server.sendError(400, "invalid_json", err.c_str());
            return;
        }
        String ssid = body["ssid"] | "";
        String password = body["password"] | "";
        bool persist = body["persist"] | true;

        if (ssid.isEmpty() || ssid.length() > 32) {
            server.sendError(400, "invalid_ssid", "SSID must be between 1 and 32 characters.");
            return;
        }
        connect(ssid, password, persist);

        JsonDocument resp;
        resp["ok"] = true;
        resp["message"] = "Wi-Fi connection initiated.";
        resp["ssid"] = ssid;
        server.sendJson(200, resp);
    }, true);

    server.on("/api/wifi/disconnect", HTTP_POST, [this, &server]() {
        JsonDocument body;
        String err;
        bool forget = false;
        if (server.parseJsonBody(body, err)) {
            forget = body["forget"] | false;
        }
        disconnect(forget);
        JsonDocument resp;
        resp["ok"] = true;
        resp["message"] = forget ? "Disconnected and forgot saved credentials." : "Disconnected.";
        server.sendJson(200, resp);
    }, true);
}
