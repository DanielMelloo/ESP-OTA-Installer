"""Tests for non-destructive main.cpp auto-injection and serial device manager."""

from installer.core.device_manager import (
    SerialMonitorSession,
    StreamingPioRunner,
    diagnose_hardware_error,
    list_serial_devices,
)
from installer.core.source_patcher import (
    SOURCE_MANAGED_TAG,
    inject_eufi_into_source,
    strip_eufi_from_source,
)
from installer.gui.app import DesktopApi


def test_source_patcher_injects_without_overwriting_user_code() -> None:
    original = (
        "#include <Arduino.h>\n"
        "#include \"app_config.h\"\n\n"
        "void setup() {\n"
        "    Serial.begin(115200);\n"
        "    // User brace inside string: \"}\"\n"
        "    pinMode(2, OUTPUT);\n"
        "}\n\n"
        "void loop() {\n"
        "    digitalWrite(2, HIGH);\n"
        "}\n"
    )
    patched, warnings = inject_eufi_into_source(original)
    assert warnings == []
    assert f"#include <EufiFramework.h> {SOURCE_MANAGED_TAG}" in patched
    assert f"    eufi.begin(); {SOURCE_MANAGED_TAG}" in patched
    assert f"    eufi.loop(); {SOURCE_MANAGED_TAG}" in patched
    # All user lines preserved verbatim
    for user_line in [
        '#include "app_config.h"',
        "    Serial.begin(115200);",
        '    // User brace inside string: "}"',
        "    pinMode(2, OUTPUT);",
        "    digitalWrite(2, HIGH);",
    ]:
        assert user_line in patched

    # Idempotent: running a second time produces identical output
    patched_twice, warnings2 = inject_eufi_into_source(patched)
    assert warnings2 == []
    assert patched_twice == patched

    # Reversible: stripping EUFI managed lines restores exact original file
    restored = strip_eufi_from_source(patched)
    assert restored == original


def test_source_patcher_ignores_commented_out_include_and_calls() -> None:
    """Regression: comments mentioning #include <EufiFramework.h> must NOT suppress real injection."""
    with_comments = (
        "#include <Arduino.h>\n"
        "// Example comment:\n"
        "//   #include <EufiFramework.h>\n"
        "//   eufi.begin(); eufi.loop();\n\n"
        "void setup() {\n"
        "    Serial.begin(115200);\n"
        "    // eufi.begin();\n"
        "}\n\n"
        "void loop() {\n"
        "    /* eufi.loop(); */\n"
        "}\n"
    )
    patched, warnings = inject_eufi_into_source(with_comments)
    assert warnings == []
    assert f"#include <EufiFramework.h> {SOURCE_MANAGED_TAG}" in patched
    assert f"    eufi.begin(); {SOURCE_MANAGED_TAG}" in patched
    assert f"    eufi.loop(); {SOURCE_MANAGED_TAG}" in patched
    assert strip_eufi_from_source(patched) == with_comments


def test_source_patcher_handles_missing_setup_gracefully() -> None:
    odd_code = "#include <Arduino.h>\nint helper() { return 42; }\n"
    patched, warnings = inject_eufi_into_source(odd_code)
    assert "int helper() { return 42; }" in patched
    assert len(warnings) == 2


def test_device_manager_and_desktop_api_device_endpoints() -> None:
    devices = list_serial_devices()
    assert isinstance(devices, list)

    runner = StreamingPioRunner()
    assert runner.is_running() is False
    poll = runner.poll(0)
    assert poll["ok"] is True
    assert poll["running"] is False

    mon = SerialMonitorSession()
    assert mon.is_connected() is False
    mpoll = mon.poll(0)
    assert mpoll["ok"] is True
    assert mpoll["connected"] is False

    api = DesktopApi()
    res = api.list_devices()
    assert res["ok"] is True
    assert isinstance(res["devices"], list)


def test_hardware_error_advisor_identifies_common_esp_and_serial_failures() -> None:
    cases = [
        (
            "PermissionError(13, 'Um dispositivo conectado ao sistema não está funcionando.', None, 31)",
            "SERIAL_DRIVER_ERR_31",
        ),
        ("A fatal error occurred: Failed to set baud rate 115200.", "SERIAL_DRIVER_ERR_31"),
        ("could not open port 'COM15': PermissionError(13, 'Acesso negado.', None, 5)", "SERIAL_PORT_BUSY"),
        ("FileNotFoundError(2, 'O sistema não pode encontrar o arquivo especificado.', None, 2)", "SERIAL_PORT_NOT_FOUND"),
        ("A fatal error occurred: Failed to connect to ESP32: Timed out waiting for packet header", "ESP_BOOTLOADER_TIMEOUT"),
        ("Invalid head of packet (0x46): Possible serial noise or corruption.", "SERIAL_TRANSFER_INSTABILITY"),
        ("A fatal error occurred: This chip is ESP32-S3 not ESP32. Wrong --chip argument?", "ESP_WRONG_CHIP"),
        ("Sketch too big; see https://support.arduino.cc", "FLASH_PARTITION_OVERFLOW"),
        ("PlatformIO CLI not found.", "PIO_CLI_MISSING"),
    ]
    for raw_err, expected_code in cases:
        advice = diagnose_hardware_error(raw_err, port="COM15")
        assert advice is not None, f"Expected advice for: {raw_err}"
        assert advice["code"] == expected_code
        assert len(advice["steps"]) >= 2


def test_streaming_pio_runner_erase_action_and_serial_release(tmp_path, monkeypatch) -> None:
    from installer.core import device_manager as dm

    captured: dict = {}

    class _FakeProc:
        def __init__(self, cmd, **kwargs):
            captured["cmd"] = cmd
            self.stdout = iter(["Erasing flash (this may take a while)...\n", "Chip erase completed successfully\n"])

        def wait(self):
            return 0

    monkeypatch.setattr(dm, "find_pio_executable", lambda: "pio")
    monkeypatch.setattr(dm.subprocess, "Popen", _FakeProc)

    api = DesktopApi()
    disconnected = {"called": False}
    monkeypatch.setattr(api.serial_monitor, "is_connected", lambda: True)
    monkeypatch.setattr(api.serial_monitor, "disconnect", lambda: disconnected.__setitem__("called", True))

    res = api.start_pio_action(str(tmp_path), "erase", env_name="esp32dev", port="COM9")
    assert res["ok"] is True
    assert disconnected["called"] is True

    # Wait briefly for fake worker thread to complete
    import time

    for _ in range(50):
        st = api.poll_pio_output(0)
        if not st["running"]:
            break
        time.sleep(0.02)

    assert "-t" in captured["cmd"] and "erase" in captured["cmd"]
    assert "--upload-port" in captured["cmd"] and "COM9" in captured["cmd"]
    assert st["returncode"] == 0
