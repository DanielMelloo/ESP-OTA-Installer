#pragma once

#include "EufiCore.h"
#include "EufiModule.h"

#ifndef EUFI_AP_DEFAULT_CHANNEL
#define EUFI_AP_DEFAULT_CHANNEL 1
#endif

#ifndef EUFI_AP_MAX_CONNECTIONS
#define EUFI_AP_MAX_CONNECTIONS 4
#endif

/**
 * Access Point & Network Mode Manager (PRD §5.4, §7):
 * - Manages STA, AP, and AP+STA network modes
 * - No hardcoded universal password: uses unique chip-derived setup SSID until configured
 * - Clearly distinguishes AP+STA coexistence from optional NAT/internet forwarding
 */
class EufiApManager : public EufiModule {
public:
    const char* id() const override { return "eufi-ap"; }
    const char* name() const override { return "Access Point Manager"; }
    const char* version() const override { return "1.0.0"; }

    bool begin(EufiKernel& kernel) override;
    void registerRoutes(EufiHttpServer& server) override;
    void appendOverview(JsonObject& overview) override;
    void registerDashboardSection(JsonArray& sections) override;

    bool applyModeAndAp(
        const String& mode,
        const String& ssid,
        const String& password,
        int channel,
        bool hidden,
        bool persist = true
    );

    static bool isNatRoutingSupported();

private:
    static String modeToString(int wifiMode);

    EufiKernel* _kernel = nullptr;
    String _apSsid;
    bool _hasApPassword = false;
    int _channel = EUFI_AP_DEFAULT_CHANNEL;
    bool _hidden = false;
    String _configuredMode = "ap_sta";

    static constexpr const char* NVS_NS = "eufi_ap";
};
