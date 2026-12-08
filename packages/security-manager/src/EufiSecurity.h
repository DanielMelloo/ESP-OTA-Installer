#pragma once

#include "EufiCore.h"
#include "EufiModule.h"

#ifndef EUFI_RECOVERY_PIN
#define EUFI_RECOVERY_PIN 0
#endif

#ifndef EUFI_RECOVERY_HOLD_MS
#define EUFI_RECOVERY_HOLD_MS 5000
#endif

#ifndef EUFI_SESSION_TTL_SEC
#define EUFI_SESSION_TTL_SEC 1800
#endif

/**
 * Security Manager implementing PRD §5.5 and §8:
 * - Zero hardcoded or universal default passwords
 * - Mandatory first-boot provisioning flow
 * - Salted iterated SHA-256 password hash persisted in ESP32 NVS
 * - Ephemeral random bearer session token with idle timeout
 * - Explicit physical GPIO recovery procedure
 */
class EufiSecurity : public EufiModule {
public:
    const char* id() const override { return "eufi-security"; }
    const char* name() const override { return "Security Manager"; }
    const char* version() const override { return "1.0.0"; }

    bool begin(EufiKernel& kernel) override;
    void loop(EufiKernel& kernel) override;
    void registerRoutes(EufiHttpServer& server) override;
    void appendOverview(JsonObject& overview) override;
    void registerDashboardSection(JsonArray& sections) override;

    bool isProvisioned() const { return _provisioned; }
    bool isTokenValid(const String& token);
    void resetProvisioning();

private:
    bool verifyPassword(const String& candidate) const;
    bool storeNewPassword(const String& password);
    String issueSessionToken();
    void checkRecoveryButton();

    static String randomHex(size_t numBytes);
    static String hashPassword(const String& saltHex, const String& password);
    static bool constantTimeEquals(const String& a, const String& b);

    EufiKernel* _kernel = nullptr;
    bool _provisioned = false;
    String _saltHex;
    String _hashHex;

    String _sessionToken;
    uint32_t _sessionLastActivityMs = 0;

    bool _recoveryPressed = false;
    uint32_t _recoveryPressStartMs = 0;

    static constexpr const char* NVS_NS = "eufi_sec";
    static constexpr size_t MIN_PASSWORD_LEN = 8;
};
