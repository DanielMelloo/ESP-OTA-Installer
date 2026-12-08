#include "EufiFramework.h"

EufiFramework eufi;

EufiFramework::EufiFramework() {}

bool EufiFramework::begin() {
    if (_initialized) {
        return true;
    }
    _kernel.registerModule(&settings);
    _kernel.registerModule(&security);
    _kernel.registerModule(&wifi);
    _kernel.registerModule(&ap);
    _kernel.registerModule(&dashboard);
    _kernel.registerModule(&ota);
    _initialized = _kernel.begin();
    return _initialized;
}

void EufiFramework::loop() {
    if (!_initialized) {
        return;
    }
    _kernel.loop();
}
