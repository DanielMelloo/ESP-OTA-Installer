"""Tests for non-destructive main.cpp auto-injection and serial device manager."""

from installer.core.device_manager import SerialMonitorSession, StreamingPioRunner, list_serial_devices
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
