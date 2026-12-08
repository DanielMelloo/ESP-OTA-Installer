#pragma once

#include <Arduino.h>
#include "EufiConfig.h"
#include "EufiHttpServer.h"
#include "EufiModule.h"
#include "EufiStorage.h"

#ifndef EUFI_HTTP_PORT
#define EUFI_HTTP_PORT 80
#endif

#ifndef EUFI_DEFAULT_HOSTNAME_PREFIX
#define EUFI_DEFAULT_HOSTNAME_PREFIX "eufi"
#endif

/**
 * Central EUFI firmware kernel managing module registration, lifecycle (begin/loop),
 * shared NVS storage, and embedded HTTP/JSON API server.
 */
class EufiKernel {
public:
    static constexpr size_t MAX_MODULES = 16;

    EufiKernel();

    bool registerModule(EufiModule* module);
    EufiModule* findModule(const char* id) const;

    size_t moduleCount() const { return _moduleCount; }
    EufiModule* moduleAt(size_t index) const { return index < _moduleCount ? _modules[index] : nullptr; }

    bool begin();
    void loop();

    void printNetworkStatus();
    void scheduleReboot(uint32_t delayMs = 800);

    EufiStorage& storage() { return _storage; }
    EufiHttpServer& server() { return _server; }

    String chipIdHex() const;
    String defaultHostname() const;

private:
    void registerCoreRoutes();

    EufiModule* _modules[MAX_MODULES] = {nullptr};
    size_t _moduleCount = 0;
    EufiStorage _storage;
    EufiHttpServer _server;
    bool _rebootPending = false;
    uint32_t _rebootAtMs = 0;
    bool _delayedBannerPrinted = false;
    uint32_t _bootMs = 0;
    bool _lastStaConnected = false;
    String _serialCmdBuf;
};
