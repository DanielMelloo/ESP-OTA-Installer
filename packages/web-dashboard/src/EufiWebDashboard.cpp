#include "EufiWebDashboard.h"
#include "EufiWebAssets.h"

#if EUFI_WEB_USE_LITTLEFS
#include <LittleFS.h>
#endif

bool EufiWebDashboard::begin(EufiKernel& kernel) {
    (void)kernel;
#if EUFI_WEB_USE_LITTLEFS
    _fsReady = LittleFS.begin(true);
    Serial.printf("[EUFI][WebDashboard] Storage mode: LittleFS (%s)\n", _fsReady ? "mounted" : "fallback to PROGMEM");
#else
    _fsReady = false;
    Serial.println("[EUFI][WebDashboard] Storage mode: PROGMEM (gzipped)");
#endif
    return true;
}

void EufiWebDashboard::sendProgmemAsset(
    EufiHttpServer& server,
    const char* mime,
    const uint8_t* data,
    size_t len
) {
    auto& raw = server.raw();
    raw.sendHeader("Content-Encoding", "gzip");
    raw.sendHeader("Cache-Control", "public, max-age=3600");
    raw.send_P(200, mime, reinterpret_cast<const char*>(data), len);
}

bool EufiWebDashboard::sendLittleFsAsset(EufiHttpServer& server, const char* path, const char* mime) {
#if EUFI_WEB_USE_LITTLEFS
    if (!_fsReady || !LittleFS.exists(path)) {
        return false;
    }
    File f = LittleFS.open(path, "r");
    if (!f) {
        return false;
    }
    auto& raw = server.raw();
    raw.sendHeader("Content-Encoding", "gzip");
    raw.sendHeader("Cache-Control", "public, max-age=3600");
    raw.streamFile(f, mime);
    f.close();
    return true;
#else
    (void)server;
    (void)path;
    (void)mime;
    return false;
#endif
}

void EufiWebDashboard::registerRoutes(EufiHttpServer& server) {
    auto serveIndex = [this, &server]() {
        if (!sendLittleFsAsset(server, "/eufi/index.html.gz", "text/html; charset=utf-8")) {
            sendProgmemAsset(server, "text/html; charset=utf-8", EUFI_WEB_INDEX_HTML_GZ, EUFI_WEB_INDEX_HTML_GZ_LEN);
        }
    };

    server.on("/", HTTP_GET, serveIndex, false);
    server.on("/index.html", HTTP_GET, serveIndex, false);

    server.on("/app.css", HTTP_GET, [this, &server]() {
        if (!sendLittleFsAsset(server, "/eufi/app.css.gz", "text/css; charset=utf-8")) {
            sendProgmemAsset(server, "text/css; charset=utf-8", EUFI_WEB_APP_CSS_GZ, EUFI_WEB_APP_CSS_GZ_LEN);
        }
    }, false);

    server.on("/app.js", HTTP_GET, [this, &server]() {
        if (!sendLittleFsAsset(server, "/eufi/app.js.gz", "application/javascript; charset=utf-8")) {
            sendProgmemAsset(server, "application/javascript; charset=utf-8", EUFI_WEB_APP_JS_GZ, EUFI_WEB_APP_JS_GZ_LEN);
        }
    }, false);

    server.onNotFound([this, &server]() {
        if (server.raw().uri().startsWith("/api/")) {
            server.sendError(404, "not_found", "API endpoint not found.");
            return;
        }
        if (!sendLittleFsAsset(server, "/eufi/index.html.gz", "text/html; charset=utf-8")) {
            sendProgmemAsset(server, "text/html; charset=utf-8", EUFI_WEB_INDEX_HTML_GZ, EUFI_WEB_INDEX_HTML_GZ_LEN);
        }
    });
}
