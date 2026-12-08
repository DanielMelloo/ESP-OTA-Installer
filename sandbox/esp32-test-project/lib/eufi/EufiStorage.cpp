#include "EufiStorage.h"

uint32_t EufiStorage::ensureSchemaVersion(const char* ns, uint32_t targetVersion) {
    Preferences prefs;
    if (!prefs.begin(ns, false)) {
        return 0;
    }
    uint32_t current = prefs.getUInt("_schema_ver", 0);
    if (current != targetVersion) {
        prefs.putUInt("_schema_ver", targetVersion);
    }
    prefs.end();
    return current;
}

String EufiStorage::getString(const char* ns, const char* key, const String& defaultValue) {
    Preferences prefs;
    if (!prefs.begin(ns, true)) {
        return defaultValue;
    }
    String val = prefs.getString(key, defaultValue);
    prefs.end();
    return val;
}

bool EufiStorage::putString(const char* ns, const char* key, const String& value) {
    Preferences prefs;
    if (!prefs.begin(ns, false)) {
        return false;
    }
    size_t written = prefs.putString(key, value);
    prefs.end();
    return written > 0 || value.isEmpty();
}

int32_t EufiStorage::getInt(const char* ns, const char* key, int32_t defaultValue) {
    Preferences prefs;
    if (!prefs.begin(ns, true)) {
        return defaultValue;
    }
    int32_t val = prefs.getInt(key, defaultValue);
    prefs.end();
    return val;
}

bool EufiStorage::putInt(const char* ns, const char* key, int32_t value) {
    Preferences prefs;
    if (!prefs.begin(ns, false)) {
        return false;
    }
    size_t written = prefs.putInt(key, value);
    prefs.end();
    return written > 0;
}

uint32_t EufiStorage::getUInt(const char* ns, const char* key, uint32_t defaultValue) {
    Preferences prefs;
    if (!prefs.begin(ns, true)) {
        return defaultValue;
    }
    uint32_t val = prefs.getUInt(key, defaultValue);
    prefs.end();
    return val;
}

bool EufiStorage::putUInt(const char* ns, const char* key, uint32_t value) {
    Preferences prefs;
    if (!prefs.begin(ns, false)) {
        return false;
    }
    size_t written = prefs.putUInt(key, value);
    prefs.end();
    return written > 0;
}

bool EufiStorage::getBool(const char* ns, const char* key, bool defaultValue) {
    Preferences prefs;
    if (!prefs.begin(ns, true)) {
        return defaultValue;
    }
    bool val = prefs.getBool(key, defaultValue);
    prefs.end();
    return val;
}

bool EufiStorage::putBool(const char* ns, const char* key, bool value) {
    Preferences prefs;
    if (!prefs.begin(ns, false)) {
        return false;
    }
    size_t written = prefs.putBool(key, value);
    prefs.end();
    return written > 0;
}

bool EufiStorage::removeKey(const char* ns, const char* key) {
    Preferences prefs;
    if (!prefs.begin(ns, false)) {
        return false;
    }
    bool ok = prefs.remove(key);
    prefs.end();
    return ok;
}

bool EufiStorage::clearNamespace(const char* ns) {
    Preferences prefs;
    if (!prefs.begin(ns, false)) {
        return false;
    }
    bool ok = prefs.clear();
    prefs.end();
    return ok;
}
