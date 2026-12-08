#pragma once

#include <Arduino.h>
#include <Preferences.h>

/**
 * Versioned NVS/Preferences persistence helper.
 * Separates global settings from module-specific namespaces and tracks schema versions
 * to support safe future migrations.
 */
class EufiStorage {
public:
    EufiStorage() = default;

    // Ensures namespace exists at targetVersion, returning previous version (0 if new).
    uint32_t ensureSchemaVersion(const char* ns, uint32_t targetVersion);

    String getString(const char* ns, const char* key, const String& defaultValue = "");
    bool putString(const char* ns, const char* key, const String& value);

    int32_t getInt(const char* ns, const char* key, int32_t defaultValue = 0);
    bool putInt(const char* ns, const char* key, int32_t value);

    uint32_t getUInt(const char* ns, const char* key, uint32_t defaultValue = 0);
    bool putUInt(const char* ns, const char* key, uint32_t value);

    bool getBool(const char* ns, const char* key, bool defaultValue = false);
    bool putBool(const char* ns, const char* key, bool value);

    bool removeKey(const char* ns, const char* key);
    bool clearNamespace(const char* ns);
};
