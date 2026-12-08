#pragma once

#include "EufiCore.h"
#include "EufiModule.h"
#include <mbedtls/sha256.h>

/**
 * OTA Manager (PRD §5.1, §8):
 * - Protected behind EufiSecurity authentication
 * - Validates ESP32 binary magic byte (0xE9), available OTA partition size,
 *   and optional X-Firmware-SHA256 header before committing update
 * - Marks running image valid on boot to support rollback-capable partition tables
 */
class EufiOtaManager : public EufiModule {
public:
    const char* id() const override { return "eufi-ota"; }
    const char* name() const override { return "OTA Manager"; }
    const char* version() const override { return "1.0.0"; }

    bool begin(EufiKernel& kernel) override;
    void registerRoutes(EufiHttpServer& server) override;
    void appendOverview(JsonObject& overview) override;
    void registerDashboardSection(JsonArray& sections) override;

private:
    static String digestToHex(const uint8_t digest[32]);

    EufiKernel* _kernel = nullptr;
    String _state = "idle";
    String _lastError;
    size_t _bytesWritten = 0;
    bool _uploadAuthorized = false;
    bool _uploadAborted = false;
    String _expectedSha256;
    mbedtls_sha256_context _shaCtx;
    bool _shaActive = false;
};
