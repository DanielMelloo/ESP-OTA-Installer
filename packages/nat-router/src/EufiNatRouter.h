#pragma once

#include "EufiCore.h"
#include "EufiModule.h"

#ifndef EUFI_NAT_ENABLED_DEFAULT
#define EUFI_NAT_ENABLED_DEFAULT 1
#endif

#ifndef EUFI_NAT_AP_IP
#define EUFI_NAT_AP_IP "192.168.40.1"
#endif

/**
 * Optional Internet Routing / NAT Manager (PRD §7):
 * - Independent, opt-in module for sharing STA internet connectivity with AP clients.
 * - Uses Arduino-ESP32 3.x (ESP-IDF 5.x) `WiFi.AP.enableNAPT(true)` when available,
 *   or lwIP `ip_napt_enable()` on custom IP_NAPT builds.
 * - Configures a dedicated AP subnet (default 192.168.40.1) to prevent upstream subnet collisions
 *   and propagates the upstream DNS server to AP DHCP clients.
 */
class EufiNatRouter : public EufiModule {
public:
    const char* id() const override { return "eufi-nat-router"; }
    const char* name() const override { return "Internet Routing (NAT)"; }
    const char* version() const override { return "1.0.0"; }

    bool begin(EufiKernel& kernel) override;
    void loop(EufiKernel& kernel) override;
    void registerRoutes(EufiHttpServer& server) override;
    void appendOverview(JsonObject& overview) override;
    void registerDashboardSection(JsonArray& sections) override;

    static bool isNaptSupported();
    bool isEnabled() const { return _enabled; }
    bool isActive() const { return _active; }

private:
    void syncNatState();
    void applyApSubnet();
    void syncDhcpDns();

    EufiKernel* _kernel = nullptr;
    bool _enabled = (EUFI_NAT_ENABLED_DEFAULT != 0);
    bool _active = false;
    String _apSubnetIp = EUFI_NAT_AP_IP;
    uint32_t _lastSyncMs = 0;
    String _lastNote;

    static constexpr const char* NVS_NS = "eufi_nat";
};
