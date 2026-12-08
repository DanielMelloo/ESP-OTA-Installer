#include "EufiNatRouter.h"

#include <WiFi.h>
#include <esp_idf_version.h>

#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
#define EUFI_HAS_ARDUINO3_NAPT 1
#include <esp_netif.h>
#elif defined(IP_NAPT) && IP_NAPT
#define EUFI_HAS_LWIP_NAPT 1
#include <lwip/lwip_napt.h>
#endif

bool EufiNatRouter::isNaptSupported() {
#if defined(EUFI_HAS_ARDUINO3_NAPT) || defined(EUFI_HAS_LWIP_NAPT)
    return true;
#else
    return false;
#endif
}

bool EufiNatRouter::begin(EufiKernel& kernel) {
    _kernel = &kernel;
    auto& st = kernel.storage();
    st.ensureSchemaVersion(NVS_NS, 1);

    _enabled = st.getBool(NVS_NS, "enabled", EUFI_NAT_ENABLED_DEFAULT != 0);
    _apSubnetIp = st.getString(NVS_NS, "ap_ip", EUFI_NAT_AP_IP);

    if (!isNaptSupported()) {
        _lastNote = "SDK does not include lwIP NAPT. Re-install with Arduino-ESP32 3.x (pioarduino) enabled.";
        Serial.println("[EUFI][NAT] WARNING: NAPT not available in current ESP32 SDK.");
        return true;
    }

    if (_enabled) {
        applyApSubnet();
    }
    syncNatState();
    return true;
}

void EufiNatRouter::applyApSubnet() {
    IPAddress ip;
    if (!ip.fromString(_apSubnetIp)) {
        ip = IPAddress(192, 168, 4, 1);
        _apSubnetIp = ip.toString();
    }
    // Only reconfigure AP IP if it actually differs from current softAP IP (avoids resetting DHCP unnecessarily)
    if (WiFi.softAPIP() == ip) {
        return;
    }
    IPAddress mask(255, 255, 255, 0);
    wifi_mode_t m = WiFi.getMode();
    if (m == WIFI_MODE_AP || m == WIFI_MODE_APSTA) {
        WiFi.softAPConfig(ip, ip, mask);
    }
}

void EufiNatRouter::syncDhcpDns() {
#if defined(EUFI_HAS_ARDUINO3_NAPT)
    IPAddress dns = WiFi.dnsIP(0);
    if (dns == IPAddress(0, 0, 0, 0)) {
        dns = IPAddress(8, 8, 8, 8);
    }
    esp_netif_t* apNetif = esp_netif_get_handle_from_ifkey("WIFI_AP_DEF");
    if (apNetif) {
        esp_netif_dns_info_t dnsInfo;
        dnsInfo.ip.u_addr.ip4.addr = static_cast<uint32_t>(dns);
        dnsInfo.ip.type = ESP_IPADDR_TYPE_V4;
        uint8_t offer = 1;  // OFFER_DNS
        esp_netif_dhcps_stop(apNetif);
        esp_netif_dhcps_option(apNetif, ESP_NETIF_OP_SET, ESP_NETIF_DOMAIN_NAME_SERVER, &offer, sizeof(offer));
        esp_netif_set_dns_info(apNetif, ESP_NETIF_DNS_MAIN, &dnsInfo);
        esp_netif_dhcps_start(apNetif);
    }
#endif
}

void EufiNatRouter::syncNatState() {
    if (!isNaptSupported()) {
        _active = false;
        return;
    }

    wifi_mode_t mode = WiFi.getMode();
    bool staConnected = (WiFi.status() == WL_CONNECTED);
    bool apRunning = (mode == WIFI_MODE_APSTA);
    bool shouldEnable = _enabled && staConnected && apRunning;

    if (shouldEnable && !_active) {
        applyApSubnet();
        syncDhcpDns();
#if defined(EUFI_HAS_ARDUINO3_NAPT)
        if (WiFi.AP.enableNAPT(true)) {
            _active = true;
            _lastNote = "Internet routing (NAPT) active: AP clients share STA connection.";
            Serial.printf("[EUFI][NAT] NAPT enabled (AP %s -> STA %s)\n",
                          WiFi.softAPIP().toString().c_str(),
                          WiFi.localIP().toString().c_str());
        } else {
            _active = false;
            _lastNote = "Failed to enable NAPT on AP interface.";
        }
#elif defined(EUFI_HAS_LWIP_NAPT)
        ip_napt_enable(static_cast<uint32_t>(WiFi.softAPIP()), 1);
        _active = true;
        _lastNote = "Internet routing (lwIP NAPT) active.";
#endif
    } else if (!shouldEnable && _active) {
#if defined(EUFI_HAS_ARDUINO3_NAPT)
        WiFi.AP.enableNAPT(false);
#elif defined(EUFI_HAS_LWIP_NAPT)
        ip_napt_enable(static_cast<uint32_t>(WiFi.softAPIP()), 0);
#endif
        _active = false;
        _lastNote = !_enabled
            ? "Internet routing disabled by user."
            : "Waiting for AP+STA mode and active Wi-Fi Station connection.";
        Serial.println("[EUFI][NAT] NAPT disabled.");
    } else if (!shouldEnable) {
        _lastNote = !_enabled
            ? "Internet routing disabled."
            : (!apRunning ? "Enable AP+STA mode to share internet." : "Waiting for Wi-Fi Station connection.");
    }
}

void EufiNatRouter::loop(EufiKernel& kernel) {
    (void)kernel;
    if ((millis() - _lastSyncMs) >= 3000) {
        _lastSyncMs = millis();
        syncNatState();
    }
}

void EufiNatRouter::appendOverview(JsonObject& overview) {
    JsonObject n = overview["nat"].to<JsonObject>();
    n["supported"] = isNaptSupported();
    n["enabled"] = _enabled;
    n["active"] = _active;
    n["ap_subnet_ip"] = _apSubnetIp;
}

void EufiNatRouter::registerDashboardSection(JsonArray& sections) {
    JsonObject sec = sections.add<JsonObject>();
    sec["id"] = "nat";
    sec["title"] = "Internet Routing";
    sec["order"] = 35;
    sec["builtin"] = true;
}

void EufiNatRouter::registerRoutes(EufiHttpServer& server) {
    server.on("/api/nat/status", HTTP_GET, [this, &server]() {
        JsonDocument doc;
        doc["ok"] = true;
        doc["supported"] = isNaptSupported();
        doc["enabled"] = _enabled;
        doc["active"] = _active;
        doc["ap_subnet_ip"] = _apSubnetIp;
        doc["sta_connected"] = (WiFi.status() == WL_CONNECTED);
        doc["sta_ip"] = (WiFi.status() == WL_CONNECTED) ? WiFi.localIP().toString() : "";
        doc["sta_dns"] = (WiFi.status() == WL_CONNECTED) ? WiFi.dnsIP(0).toString() : "";
        doc["ap_ip"] = WiFi.softAPIP().toString();
        doc["ap_clients"] = WiFi.softAPgetStationNum();
        doc["note"] = _lastNote;
        server.sendJson(200, doc);
    }, false);

    server.on("/api/nat/config", HTTP_POST, [this, &server]() {
        JsonDocument body;
        String err;
        if (!server.parseJsonBody(body, err)) {
            server.sendError(400, "invalid_json", err.c_str());
            return;
        }
        bool newEnabled = body["enabled"] | _enabled;
        String newApIp = body["ap_subnet_ip"] | _apSubnetIp;
        IPAddress parsed;
        if (!parsed.fromString(newApIp)) {
            server.sendError(400, "invalid_ip", "AP subnet IP must be a valid IPv4 address (e.g. 192.168.40.1).");
            return;
        }

        _enabled = newEnabled;
        _apSubnetIp = parsed.toString();

        if (_kernel) {
            auto& st = _kernel->storage();
            st.putBool(NVS_NS, "enabled", _enabled);
            st.putString(NVS_NS, "ap_ip", _apSubnetIp);
        }

        if (_enabled && isNaptSupported()) {
            applyApSubnet();
        }
        syncNatState();

        JsonDocument resp;
        resp["ok"] = true;
        resp["enabled"] = _enabled;
        resp["active"] = _active;
        resp["supported"] = isNaptSupported();
        resp["note"] = _lastNote;
        server.sendJson(200, resp);
    }, true);
}
