"""Tests for project detection and compatibility diagnostics."""

from pathlib import Path

from installer.core.detector import detect_project
from installer.core.diagnostics import diagnose_project


def _make_pio_project(tmp_path: Path, ini_content: str, main_cpp: str = "void setup(){}\nvoid loop(){}\n") -> Path:
    (tmp_path / "platformio.ini").write_text(ini_content, encoding="utf-8")
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src" / "main.cpp").write_text(main_cpp, encoding="utf-8")
    return tmp_path


def test_detect_platformio_esp32_and_diagnose_ok(tmp_path: Path) -> None:
    proj_dir = _make_pio_project(
        tmp_path,
        """
[env:esp32dev]
platform = espressif32
board = esp32dev
framework = arduino
monitor_speed = 115200
""",
    )
    info = detect_project(proj_dir)
    assert info.project_type == "platformio"
    assert info.selected_env == "esp32dev"
    assert info.detected_board == "esp32dev"
    assert info.board_family == "esp32"
    assert info.detected_framework == "arduino"
    assert info.has_main_source is True

    diag = diagnose_project(info)
    assert diag.compatible is True
    assert diag.capabilities["supported_platform"] is True
    assert diag.capabilities["ota_supported"] is True
    assert diag.capabilities["nat_routing_enabled"] is False
    codes = {i.code for i in diag.items}
    assert "NET_AP_STA_NO_NAT" in codes
    assert "SEC_PROVISIONING_POLICY" in codes


def test_detect_non_ota_partition_and_webserver_conflict(tmp_path: Path) -> None:
    proj_dir = _make_pio_project(
        tmp_path,
        """
[env:esp32s3]
platform = espressif32
board = esp32-s3-devkitc-1
framework = arduino
board_build.partitions = huge_app.csv
""",
        main_cpp="#include <WebServer.h>\nWebServer server(80);\nvoid setup(){}\nvoid loop(){}\n",
    )
    info = detect_project(proj_dir)
    assert info.board_family == "esp32s3"
    diag = diagnose_project(info)
    assert diag.compatible is True
    assert diag.capabilities["ota_supported"] is False
    codes = {i.code for i in diag.items}
    assert "OTA_PARTITION_INCOMPATIBLE" in codes
    assert "CONFLICT_WEBSERVER" in codes


def test_detect_unsupported_platform_and_unknown_dir(tmp_path: Path) -> None:
    avr_dir = tmp_path / "avr"
    avr_dir.mkdir()
    _make_pio_project(
        avr_dir,
        """
[env:uno]
platform = atmelavr
board = uno
framework = arduino
""",
    )
    info = detect_project(avr_dir)
    diag = diagnose_project(info)
    assert diag.compatible is False
    assert any(i.code == "PLAT_UNSUPPORTED" for i in diag.errors)

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    unknown_info = detect_project(empty_dir)
    assert unknown_info.project_type == "unknown"
    unknown_diag = diagnose_project(unknown_info)
    assert unknown_diag.compatible is False
    assert any(i.code == "PROJ_UNKNOWN" for i in unknown_diag.errors)


def test_detect_arduino_ino_project(tmp_path: Path) -> None:
    (tmp_path / "blink.ino").write_text("void setup(){}\nvoid loop(){}\n", encoding="utf-8")
    info = detect_project(tmp_path)
    assert info.project_type == "arduino"
    assert info.main_source_path == "blink.ino"
    diag = diagnose_project(info)
    assert any(i.code == "PROJ_ARDUINO_LIMITED" for i in diag.warnings)
