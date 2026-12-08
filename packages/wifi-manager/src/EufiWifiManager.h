#pragma once

#include "EufiCore.h"
#include "EufiModule.h"

/**
 * Wi-Fi Station Manager (PRD §5.3):
 * - Scans nearby SSIDs with RSSI and encryption type
 * - Connects/disconnects cleanly without blocking loop()
 * - Persists credentials in NVS ("eufi_wifi") without ever exposing passwords in API or logs
 */
class EufiWifiManager : public EufiModule {
public:
    const char* id() const override { return "eufi-wifi"; }
    const char* name() const override { return "Wi-Fi Manager"; }
    const char* version() const override { return "1.0.0"; }

    bool begin(EufiKernel& kernel) override;
    void loop(EufiKernel& kernel) override;
    void registerRoutes(EufiHttpServer& server) override;
    void appendOverview(JsonObject& overview) override;
    void registerDashboardSection(JsonArray& sections) override;

    bool connect(const String& ssid, const String& password, bool persist = true);
    void disconnect(bool forgetSaved = false);

private:
    static const char* authModeName(uint8_t authMode);
    static const char* wifiStatusName(int status);

    EufiKernel* _kernel = nullptr;
    String _savedSsid;
    bool _hasSavedPassword = false;
    bool _autoConnect = true;
    uint32_t _lastReconnectAttemptMs = 0;

    static constexpr const char* NVS_NS = "eufi_wifi";
    static constexpr uint32_t RECONNECT_INTERVAL_MS = 15000;
};
