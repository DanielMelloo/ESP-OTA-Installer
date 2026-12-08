#include "EufiSecurity.h"

#include <esp_random.h>
#include <esp_system.h>
#include <mbedtls/sha256.h>

String EufiSecurity::randomHex(size_t numBytes) {
    static const char HEX_CHARS[] = "0123456789abcdef";
    uint8_t buf[32];
    if (numBytes > sizeof(buf)) {
        numBytes = sizeof(buf);
    }
    esp_fill_random(buf, numBytes);
    String out;
    out.reserve(numBytes * 2);
    for (size_t i = 0; i < numBytes; ++i) {
        out += HEX_CHARS[(buf[i] >> 4) & 0x0F];
        out += HEX_CHARS[buf[i] & 0x0F];
    }
    return out;
}

String EufiSecurity::hashPassword(const String& saltHex, const String& password) {
    uint8_t digest[32];
    String combined = saltHex + ":" + password;
    mbedtls_sha256(
        reinterpret_cast<const unsigned char*>(combined.c_str()),
        combined.length(),
        digest,
        0
    );
    // Iterated key stretching (1024 rounds)
    for (int i = 0; i < 1024; ++i) {
        mbedtls_sha256(digest, sizeof(digest), digest, 0);
    }

    static const char HEX_CHARS[] = "0123456789abcdef";
    String hexOut;
    hexOut.reserve(64);
    for (size_t i = 0; i < sizeof(digest); ++i) {
        hexOut += HEX_CHARS[(digest[i] >> 4) & 0x0F];
        hexOut += HEX_CHARS[digest[i] & 0x0F];
    }
    return hexOut;
}

bool EufiSecurity::constantTimeEquals(const String& a, const String& b) {
    if (a.length() != b.length()) {
        return false;
    }
    uint8_t diff = 0;
    for (size_t i = 0; i < a.length(); ++i) {
        diff |= static_cast<uint8_t>(a[i] ^ b[i]);
    }
    return diff == 0;
}

bool EufiSecurity::begin(EufiKernel& kernel) {
    _kernel = &kernel;
    auto& st = kernel.storage();
    st.ensureSchemaVersion(NVS_NS, 1);

    _provisioned = st.getBool(NVS_NS, "provisioned", false);
    if (_provisioned) {
        _saltHex = st.getString(NVS_NS, "salt", "");
        _hashHex = st.getString(NVS_NS, "hash", "");
        if (_saltHex.length() < 16 || _hashHex.length() != 64) {
            _provisioned = false;
        }
    }

    if (EUFI_RECOVERY_PIN >= 0) {
        pinMode(EUFI_RECOVERY_PIN, INPUT_PULLUP);
    }

    // Attach auth middleware to HTTP server
    kernel.server().setAuthChecker([this](EufiHttpServer& srv) -> bool {
        if (!_provisioned) {
            srv.sendError(
                403,
                "provisioning_required",
                "Device requires initial security provisioning before accessing protected operations."
            );
            return false;
        }
        String token = srv.extractAuthToken();
        if (!isTokenValid(token)) {
            srv.sendError(401, "unauthorized", "Valid authentication token required.");
            return false;
        }
        return true;
    });

    Serial.printf("[EUFI][Security] State: %s (recovery GPIO: %d)\n",
                  _provisioned ? "PROVISIONED" : "PROVISIONING_REQUIRED",
                  (int)EUFI_RECOVERY_PIN);
    return true;
}

void EufiSecurity::loop(EufiKernel& kernel) {
    (void)kernel;
    checkRecoveryButton();
}

void EufiSecurity::checkRecoveryButton() {
    if (EUFI_RECOVERY_PIN < 0) {
        return;
    }
    bool low = (digitalRead(EUFI_RECOVERY_PIN) == LOW);
    if (low) {
        if (!_recoveryPressed) {
            _recoveryPressed = true;
            _recoveryPressStartMs = millis();
        } else if ((millis() - _recoveryPressStartMs) >= (uint32_t)EUFI_RECOVERY_HOLD_MS) {
            Serial.println("[EUFI][Security] Hardware recovery triggered — resetting credentials.");
            resetProvisioning();
            _recoveryPressed = false;
            delay(500);
        }
    } else {
        _recoveryPressed = false;
    }
}

void EufiSecurity::resetProvisioning() {
    _provisioned = false;
    _saltHex = "";
    _hashHex = "";
    _sessionToken = "";
    if (_kernel) {
        _kernel->storage().clearNamespace(NVS_NS);
        _kernel->storage().ensureSchemaVersion(NVS_NS, 1);
    }
}

bool EufiSecurity::verifyPassword(const String& candidate) const {
    if (!_provisioned || _saltHex.isEmpty() || _hashHex.isEmpty()) {
        return false;
    }
    String computed = hashPassword(_saltHex, candidate);
    return constantTimeEquals(computed, _hashHex);
}

bool EufiSecurity::storeNewPassword(const String& password) {
    if (!_kernel || password.length() < MIN_PASSWORD_LEN) {
        return false;
    }
    String newSalt = randomHex(16);
    String newHash = hashPassword(newSalt, password);

    auto& st = _kernel->storage();
    bool ok = st.putString(NVS_NS, "salt", newSalt) &&
              st.putString(NVS_NS, "hash", newHash) &&
              st.putBool(NVS_NS, "provisioned", true);
    if (ok) {
        _saltHex = newSalt;
        _hashHex = newHash;
        _provisioned = true;
    }
    return ok;
}

String EufiSecurity::issueSessionToken() {
    _sessionToken = randomHex(24);
    _sessionLastActivityMs = millis();
    return _sessionToken;
}

bool EufiSecurity::isTokenValid(const String& token) {
    if (_sessionToken.isEmpty() || token.isEmpty()) {
        return false;
    }
    uint32_t ttlMs = (uint32_t)EUFI_SESSION_TTL_SEC * 1000UL;
    if ((millis() - _sessionLastActivityMs) > ttlMs) {
        _sessionToken = "";
        return false;
    }
    if (!constantTimeEquals(token, _sessionToken)) {
        return false;
    }
    _sessionLastActivityMs = millis();
    return true;
}

void EufiSecurity::appendOverview(JsonObject& overview) {
    JsonObject sec = overview["security"].to<JsonObject>();
    sec["provisioned"] = _provisioned;
    sec["recovery_pin"] = (int)EUFI_RECOVERY_PIN;
    sec["recovery_hold_ms"] = (int)EUFI_RECOVERY_HOLD_MS;
}

void EufiSecurity::registerDashboardSection(JsonArray& sections) {
    JsonObject sec = sections.add<JsonObject>();
    sec["id"] = "security";
    sec["title"] = "Security";
    sec["order"] = 40;
    sec["builtin"] = true;
}

void EufiSecurity::registerRoutes(EufiHttpServer& server) {
    server.on("/api/security/status", HTTP_GET, [this, &server]() {
        JsonDocument doc;
        doc["ok"] = true;
        doc["provisioned"] = _provisioned;
        doc["authenticated"] = _provisioned && isTokenValid(server.extractAuthToken());
        doc["min_password_length"] = (int)MIN_PASSWORD_LEN;
        doc["recovery_pin"] = (int)EUFI_RECOVERY_PIN;
        doc["recovery_hold_ms"] = (int)EUFI_RECOVERY_HOLD_MS;
        server.sendJson(200, doc);
    }, false);

    server.on("/api/security/provision", HTTP_POST, [this, &server]() {
        if (_provisioned) {
            server.sendError(409, "already_provisioned", "Device is already provisioned.");
            return;
        }
        JsonDocument body;
        String err;
        if (!server.parseJsonBody(body, err)) {
            server.sendError(400, "invalid_json", err.c_str());
            return;
        }
        String pwd = body["password"] | "";
        if (pwd.length() < MIN_PASSWORD_LEN) {
            server.sendError(400, "weak_password", "Password must be at least 8 characters long.");
            return;
        }
        if (!storeNewPassword(pwd)) {
            server.sendError(500, "storage_error", "Failed to store provisioned credentials.");
            return;
        }
        String tok = issueSessionToken();
        JsonDocument resp;
        resp["ok"] = true;
        resp["provisioned"] = true;
        resp["token"] = tok;
        resp["message"] = "Device provisioned securely.";
        server.sendJson(200, resp);
    }, false);

    server.on("/api/security/login", HTTP_POST, [this, &server]() {
        if (!_provisioned) {
            server.sendError(403, "provisioning_required", "Complete initial provisioning first.");
            return;
        }
        JsonDocument body;
        String err;
        if (!server.parseJsonBody(body, err)) {
            server.sendError(400, "invalid_json", err.c_str());
            return;
        }
        String pwd = body["password"] | "";
        if (!verifyPassword(pwd)) {
            server.sendError(401, "invalid_credentials", "Invalid password.");
            return;
        }
        String tok = issueSessionToken();
        JsonDocument resp;
        resp["ok"] = true;
        resp["token"] = tok;
        resp["expires_in_sec"] = (int)EUFI_SESSION_TTL_SEC;
        server.sendJson(200, resp);
    }, false);

    server.on("/api/security/logout", HTTP_POST, [this, &server]() {
        _sessionToken = "";
        JsonDocument resp;
        resp["ok"] = true;
        resp["message"] = "Logged out.";
        server.sendJson(200, resp);
    }, true);

    server.on("/api/security/password", HTTP_POST, [this, &server]() {
        JsonDocument body;
        String err;
        if (!server.parseJsonBody(body, err)) {
            server.sendError(400, "invalid_json", err.c_str());
            return;
        }
        String currentPwd = body["current_password"] | "";
        String newPwd = body["new_password"] | "";
        if (!verifyPassword(currentPwd)) {
            server.sendError(401, "invalid_credentials", "Current password is incorrect.");
            return;
        }
        if (newPwd.length() < MIN_PASSWORD_LEN) {
            server.sendError(400, "weak_password", "New password must be at least 8 characters long.");
            return;
        }
        if (!storeNewPassword(newPwd)) {
            server.sendError(500, "storage_error", "Failed to update password.");
            return;
        }
        String tok = issueSessionToken();
        JsonDocument resp;
        resp["ok"] = true;
        resp["token"] = tok;
        resp["message"] = "Password updated.";
        server.sendJson(200, resp);
    }, true);
}
