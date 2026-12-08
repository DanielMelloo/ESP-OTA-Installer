#include "EufiOtaManager.h"

#include <Update.h>
#include <esp_ota_ops.h>

String EufiOtaManager::digestToHex(const uint8_t digest[32]) {
    static const char HEX_CHARS[] = "0123456789abcdef";
    String out;
    out.reserve(64);
    for (int i = 0; i < 32; ++i) {
        out += HEX_CHARS[(digest[i] >> 4) & 0x0F];
        out += HEX_CHARS[digest[i] & 0x0F];
    }
    return out;
}

bool EufiOtaManager::begin(EufiKernel& kernel) {
    _kernel = &kernel;

    // Confirm currently running OTA app if pending verification (safe rollback support)
    const esp_partition_t* running = esp_ota_get_running_partition();
    if (running) {
        esp_ota_img_states_t otaState;
        if (esp_ota_get_state_partition(running, &otaState) == ESP_OK) {
            if (otaState == ESP_OTA_IMG_PENDING_VERIFY) {
                esp_ota_mark_app_valid_cancel_rollback();
                Serial.println("[EUFI][OTA] Verified new firmware image; rollback cancelled.");
            }
        }
    }
    return true;
}

void EufiOtaManager::appendOverview(JsonObject& overview) {
    JsonObject o = overview["ota"].to<JsonObject>();
    const esp_partition_t* running = esp_ota_get_running_partition();
    const esp_partition_t* next = esp_ota_get_next_update_partition(nullptr);
    o["state"] = _state;
    o["supported"] = (next != nullptr);
    o["running_partition"] = running ? running->label : "unknown";
    o["next_partition"] = next ? next->label : "none";
}

void EufiOtaManager::registerDashboardSection(JsonArray& sections) {
    JsonObject sec = sections.add<JsonObject>();
    sec["id"] = "ota";
    sec["title"] = "OTA Updates";
    sec["order"] = 50;
    sec["builtin"] = true;
}

void EufiOtaManager::registerRoutes(EufiHttpServer& server) {
    server.on("/api/ota/status", HTTP_GET, [this, &server]() {
        JsonDocument doc;
        const esp_partition_t* running = esp_ota_get_running_partition();
        const esp_partition_t* next = esp_ota_get_next_update_partition(nullptr);
        doc["ok"] = true;
        doc["state"] = _state;
        doc["last_error"] = _lastError;
        doc["bytes_written"] = _bytesWritten;
        doc["ota_supported"] = (next != nullptr);
        doc["free_sketch_space"] = ESP.getFreeSketchSpace();
        doc["running_partition"] = running ? running->label : "unknown";
        doc["next_partition"] = next ? next->label : "none";
        server.sendJson(200, doc);
    }, false);

    server.onUpload(
        "/api/ota/upload",
        HTTP_POST,
        [this, &server]() {
            if (!_uploadAuthorized) {
                return;
            }
            if (_uploadAborted || Update.hasError()) {
                _state = "failed";
                server.sendError(400, "ota_failed", _lastError.isEmpty() ? "OTA update failed." : _lastError.c_str());
                return;
            }
            JsonDocument resp;
            resp["ok"] = true;
            resp["state"] = _state;
            resp["bytes_written"] = _bytesWritten;
            resp["message"] = "Firmware verified and flashed. Rebooting device...";
            server.sendJson(200, resp);
            if (_kernel) {
                _kernel->scheduleReboot(1000);
            }
        },
        [this, &server]() {
            HTTPUpload& upload = server.raw().upload();
            if (upload.status == UPLOAD_FILE_START) {
                _uploadAuthorized = true;
                _uploadAborted = false;
                _bytesWritten = 0;
                _lastError = "";
                _state = "uploading";

                const esp_partition_t* next = esp_ota_get_next_update_partition(nullptr);
                if (!next) {
                    _uploadAborted = true;
                    _lastError = "No OTA target partition available on this flash layout.";
                    return;
                }

                _expectedSha256 = server.raw().hasHeader("X-Firmware-SHA256")
                    ? server.raw().header("X-Firmware-SHA256")
                    : "";
                _expectedSha256.trim();
                _expectedSha256.toLowerCase();

                mbedtls_sha256_init(&_shaCtx);
                mbedtls_sha256_starts(&_shaCtx, 0);
                _shaActive = true;

                if (!Update.begin(UPDATE_SIZE_UNKNOWN, U_FLASH)) {
                    _uploadAborted = true;
                    _lastError = String("Update.begin failed: ") + Update.errorString();
                }
            } else if (upload.status == UPLOAD_FILE_WRITE) {
                if (_uploadAborted) {
                    return;
                }
                // Validate ESP32 image magic byte (0xE9) on first chunk
                if (_bytesWritten == 0 && upload.currentSize > 0 && upload.buf[0] != 0xE9) {
                    _uploadAborted = true;
                    _lastError = "Invalid firmware image header (expected ESP32 magic byte 0xE9).";
                    Update.abort();
                    return;
                }
                if ((_bytesWritten + upload.currentSize) > ESP.getFreeSketchSpace()) {
                    _uploadAborted = true;
                    _lastError = "Firmware binary exceeds available OTA partition size.";
                    Update.abort();
                    return;
                }
                if (_shaActive) {
                    mbedtls_sha256_update(&_shaCtx, upload.buf, upload.currentSize);
                }
                size_t written = Update.write(upload.buf, upload.currentSize);
                if (written != upload.currentSize) {
                    _uploadAborted = true;
                    _lastError = String("Flash write error: ") + Update.errorString();
                    Update.abort();
                    return;
                }
                _bytesWritten += written;
            } else if (upload.status == UPLOAD_FILE_END) {
                uint8_t digest[32] = {0};
                if (_shaActive) {
                    mbedtls_sha256_finish(&_shaCtx, digest);
                    mbedtls_sha256_free(&_shaCtx);
                    _shaActive = false;
                }
                if (_uploadAborted) {
                    return;
                }
                if (!_expectedSha256.isEmpty()) {
                    String actual = digestToHex(digest);
                    if (actual != _expectedSha256) {
                        _uploadAborted = true;
                        _lastError = "SHA-256 integrity mismatch; firmware rejected.";
                        Update.abort();
                        return;
                    }
                }
                if (!Update.end(true)) {
                    _uploadAborted = true;
                    _lastError = String("Update.end failed: ") + Update.errorString();
                    return;
                }
                _state = "success";
                Serial.printf("[EUFI][OTA] Update succeeded (%u bytes)\n", (unsigned)_bytesWritten);
            } else if (upload.status == UPLOAD_FILE_ABORTED) {
                if (_shaActive) {
                    mbedtls_sha256_free(&_shaCtx);
                    _shaActive = false;
                }
                _uploadAborted = true;
                _state = "aborted";
                _lastError = "Upload aborted by client.";
                Update.abort();
            }
        },
        true
    );
}
