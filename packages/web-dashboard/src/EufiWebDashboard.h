#pragma once

#include "EufiCore.h"
#include "EufiModule.h"

#ifndef EUFI_WEB_USE_LITTLEFS
#define EUFI_WEB_USE_LITTLEFS 0
#endif

/**
 * Embedded Web Dashboard (PRD §5.2, §6):
 * - Serves gzipped SPA from PROGMEM (default) or LittleFS (/eufi/*.gz)
 * - Dynamically renders sections registered by active modules via /api/dashboard/sections
 */
class EufiWebDashboard : public EufiModule {
public:
    const char* id() const override { return "eufi-web-dashboard"; }
    const char* name() const override { return "Web Dashboard"; }
    const char* version() const override { return "1.0.0"; }

    bool begin(EufiKernel& kernel) override;
    void registerRoutes(EufiHttpServer& server) override;

private:
    void sendProgmemAsset(EufiHttpServer& server, const char* mime, const uint8_t* data, size_t len);
    bool sendLittleFsAsset(EufiHttpServer& server, const char* path, const char* mime);

    bool _fsReady = false;
};
