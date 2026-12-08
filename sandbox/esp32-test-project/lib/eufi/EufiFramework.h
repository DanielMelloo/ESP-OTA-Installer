#pragma once
// Auto-generated facade by ESP Universal Framework Installer.
// Include <EufiFramework.h> in your src/main.cpp and call eufi.begin() / eufi.loop().
#include "EufiConfig.h"
#include "EufiCore.h"
#include "EufiDeviceSettings.h"
#include "EufiSecurity.h"
#include "EufiWifiManager.h"
#include "EufiApManager.h"
#include "EufiWebDashboard.h"
#include "EufiOtaManager.h"

class EufiFramework {
public:
    EufiFramework();
    bool begin();
    void loop();
    EufiKernel& kernel() { return _kernel; }
    EufiDeviceSettings& settingsModule() { return settings; }
    EufiSecurity& securityModule() { return security; }
    EufiWifiManager& wifiModule() { return wifi; }
    EufiApManager& apModule() { return ap; }
    EufiWebDashboard& dashboardModule() { return dashboard; }
    EufiOtaManager& otaModule() { return ota; }

private:
    EufiKernel _kernel;
    EufiDeviceSettings settings;
    EufiSecurity security;
    EufiWifiManager wifi;
    EufiApManager ap;
    EufiWebDashboard dashboard;
    EufiOtaManager ota;
    bool _initialized = false;
};

extern EufiFramework eufi;
