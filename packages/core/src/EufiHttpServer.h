#pragma once

#include <Arduino.h>
#include <ArduinoJson.h>
#include <WebServer.h>
#include <functional>

/**
 * HTTP/JSON server abstraction with pluggable authentication middleware.
 * Sensitive routes declare requireAuth=true and are automatically gated by EufiSecurity.
 */
class EufiHttpServer {
public:
    using RouteHandler = std::function<void()>;
    using UploadHandler = std::function<void()>;
    // Returns true if authorized; if false, checker writes the 401/403 JSON response.
    using AuthChecker = std::function<bool(EufiHttpServer&)>;

    explicit EufiHttpServer(uint16_t port = 80);

    void begin();
    void handleClient();
    uint16_t port() const { return _port; }

    void setAuthChecker(AuthChecker checker);
    bool checkAuth();

    void on(const char* uri, HTTPMethod method, RouteHandler handler, bool requireAuth = false);
    void onUpload(
        const char* uri,
        HTTPMethod method,
        RouteHandler completeHandler,
        UploadHandler uploadHandler,
        bool requireAuth = true
    );
    void onNotFound(RouteHandler handler);

    void sendJson(int statusCode, const JsonDocument& doc);
    void sendError(int statusCode, const char* code, const char* message);
    bool parseJsonBody(JsonDocument& doc, String& errorOut);

    String extractAuthToken();
    WebServer& raw() { return _server; }

private:
    WebServer _server;
    uint16_t _port = 80;
    AuthChecker _authChecker = nullptr;
    bool _started = false;
};
