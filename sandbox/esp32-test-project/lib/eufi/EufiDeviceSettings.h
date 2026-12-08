#pragma once

#include "EufiCore.h"
#include "EufiModule.h"

/**
 * Global device settings manager and module settings aggregator.
 * Persists global settings in NVS namespace "eufi_dev" (schema v1).
 */
class EufiDeviceSettings : public EufiModule {
public:
    const char* id() const override { return "eufi-device-settings"; }
    const char* name() const override { return "Device Settings"; }
    const char* version() const override { return "1.0.0"; }

    bool begin(EufiKernel& kernel) override;
    void registerRoutes(EufiHttpServer& server) override;
    void appendOverview(JsonObject& overview) override;
    void registerDashboardSection(JsonArray& sections) override;

    String deviceName() const { return _deviceName; }
    String hostname() const { return _hostname; }
    String timezone() const { return _timezone; }

private:
    EufiKernel* _kernel = nullptr;
    String _deviceName;
    String _hostname;
    String _timezone;
    static constexpr const char* NVS_NS = "eufi_dev";
};
