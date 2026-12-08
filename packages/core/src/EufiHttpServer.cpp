#include "EufiHttpServer.h"

static const char* COLLECTED_HEADERS[] = {"Authorization", "X-EUFI-Token", "X-Firmware-SHA256"};

EufiHttpServer::EufiHttpServer(uint16_t port) : _server(port), _port(port) {}

void EufiHttpServer::begin() {
    if (_started) {
        return;
    }
    _server.collectHeaders(COLLECTED_HEADERS, sizeof(COLLECTED_HEADERS) / sizeof(COLLECTED_HEADERS[0]));
    _server.begin();
    _started = true;
}

void EufiHttpServer::handleClient() {
    if (_started) {
        _server.handleClient();
    }
}

void EufiHttpServer::setAuthChecker(AuthChecker checker) {
    _authChecker = checker;
}

bool EufiHttpServer::checkAuth() {
    if (!_authChecker) {
        return true;
    }
    return _authChecker(*this);
}

void EufiHttpServer::on(const char* uri, HTTPMethod method, RouteHandler handler, bool requireAuth) {
    _server.on(uri, method, [this, handler, requireAuth]() {
        if (requireAuth && !checkAuth()) {
            return;
        }
        handler();
    });
}

void EufiHttpServer::onUpload(
    const char* uri,
    HTTPMethod method,
    RouteHandler completeHandler,
    UploadHandler uploadHandler,
    bool requireAuth
) {
    _server.on(
        uri,
        method,
        [this, completeHandler, requireAuth]() {
            if (requireAuth && !checkAuth()) {
                return;
            }
            completeHandler();
        },
        [this, uploadHandler, requireAuth]() {
            // Note: onUpload fires chunks before completeHandler.
            // Check token on UPLOAD_FILE_START inside handler or via checkAuth.
            if (requireAuth && _server.upload().status == UPLOAD_FILE_START) {
                if (!checkAuth()) {
                    return;
                }
            }
            uploadHandler();
        }
    );
}

void EufiHttpServer::onNotFound(RouteHandler handler) {
    _server.onNotFound(handler);
}

void EufiHttpServer::sendJson(int statusCode, const JsonDocument& doc) {
    String payload;
    serializeJson(doc, payload);
    _server.sendHeader("Cache-Control", "no-store");
    _server.send(statusCode, "application/json", payload);
}

void EufiHttpServer::sendError(int statusCode, const char* code, const char* message) {
    JsonDocument doc;
    doc["ok"] = false;
    doc["error"] = code;
    doc["message"] = message;
    sendJson(statusCode, doc);
}

bool EufiHttpServer::parseJsonBody(JsonDocument& doc, String& errorOut) {
    if (!_server.hasArg("plain")) {
        errorOut = "Missing JSON request body.";
        return false;
    }
    DeserializationError err = deserializeJson(doc, _server.arg("plain"));
    if (err) {
        errorOut = String("Invalid JSON: ") + err.c_str();
        return false;
    }
    return true;
}

String EufiHttpServer::extractAuthToken() {
    if (_server.hasHeader("Authorization")) {
        String auth = _server.header("Authorization");
        auth.trim();
        if (auth.startsWith("Bearer ") || auth.startsWith("bearer ")) {
            return auth.substring(7);
        }
    }
    if (_server.hasHeader("X-EUFI-Token")) {
        String tok = _server.header("X-EUFI-Token");
        tok.trim();
        return tok;
    }
    return "";
}
