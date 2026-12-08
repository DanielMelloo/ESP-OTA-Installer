#pragma once

#include <Arduino.h>
#include <ArduinoJson.h>

class EufiKernel;
class EufiHttpServer;

/**
 * Base contract for all installable EUFI firmware modules.
 * Modules extend behavior, HTTP endpoints, settings, and dashboard tabs
 * without manually editing core firmware or dashboard source files.
 */
class EufiModule {
public:
    virtual ~EufiModule() = default;

    virtual const char* id() const = 0;
    virtual const char* name() const = 0;
    virtual const char* version() const = 0;

    virtual bool begin(EufiKernel& kernel) = 0;
    virtual void loop(EufiKernel& kernel) {}
    virtual void registerRoutes(EufiHttpServer& server) {}

    // Optional hooks for extensible Overview, Dashboard tabs, and Settings
    virtual void appendOverview(JsonObject& overview) {}
    virtual void registerDashboardSection(JsonArray& sections) {}
    virtual void registerSettings(JsonArray& fields) {}
    virtual bool applySettings(JsonObjectConst& values, String& errorOut) {
        (void)values;
        (void)errorOut;
        return true;
    }
};
