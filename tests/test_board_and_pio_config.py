"""Tests for Phase 2B: board ID detection, confidence levels, PlatformIO extends/interpolation, and ESP8266 profile."""

from __future__ import annotations

from pathlib import Path

import pytest

from installer.core import detector
from installer.core.detector import detect_project, identify_board
from installer.core.diagnostics import diagnose_project

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"


def _make_pio_project(tmp_path: Path, ini_content: str) -> Path:
    (tmp_path / "platformio.ini").write_text(ini_content, encoding="utf-8")
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src" / "main.cpp").write_text("void setup(){}\nvoid loop(){}\n", encoding="utf-8")
    return tmp_path


@pytest.mark.unit
@pytest.mark.parametrize(
    ("board_id", "expected_family", "expected_flash"),
    [
        ("esp32dev", "esp32", 4),
        ("esp32-s3-devkitc-1", "esp32s3", 8),
        ("esp32-c3-devkitm-1", "esp32c3", 4),
        ("esp32-s2-saola-1", "esp32s2", 4),
        ("esp32-c6-devkitc-1", "esp32c6", 4),
        ("esp32-h2-devkitm-1", "esp32h2", 4),
        ("nodemcuv2", "esp8266", 4),
    ],
)
def test_official_board_registry_high_confidence(
    tmp_path: Path, board_id: str, expected_family: str, expected_flash: int
) -> None:
    platform = "espressif8266" if expected_family == "esp8266" else "espressif32"
    proj = _make_pio_project(
        tmp_path,
        f"[env:test]\nplatform = {platform}\nboard = {board_id}\nframework = arduino\n",
    )
    info = detect_project(proj)
    assert info.board_family == expected_family
    assert info.board_detection_source == "board_id_registry"
    assert info.board_detection_confidence == "high"
    assert info.detected_flash_mb == expected_flash

    diag = diagnose_project(info)
    assert any(i.code == "BOARD_DETECTION_HIGH" for i in diag.items)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("board_id", "expected_family"),
    [
        ("custom_esp32s3_board", "esp32s3"),
        ("my_esp32c3_node", "esp32c3"),
        ("acme_esp32_custom", "esp32"),
    ],
)
def test_board_name_heuristic_low_confidence(
    tmp_path: Path, board_id: str, expected_family: str
) -> None:
    proj = _make_pio_project(
        tmp_path,
        f"[env:test]\nplatform = espressif32\nboard = {board_id}\nframework = arduino\n",
    )
    info = detect_project(proj)
    assert info.board_family == expected_family
    assert info.board_detection_source == "name_heuristic"
    assert info.board_detection_confidence == "low"
    assert info.detected_flash_mb is None

    diag = diagnose_project(info)
    assert any(i.code == "BOARD_DETECTION_HEURISTIC" and i.severity == "info" for i in diag.items)


@pytest.mark.unit
def test_unknown_board_never_claims_esp32_from_platform_name() -> None:
    proj = FIXTURES_DIR / "pio_unknown_board"
    info = detect_project(proj)
    assert info.detected_board == "custom_mystery_board_v1"
    assert info.board_family == "unknown"
    assert info.board_detection_source == "unresolved"
    assert info.board_detection_confidence == "none"

    diag = diagnose_project(info)
    assert any(i.code == "BOARD_DETECTION_UNKNOWN" for i in diag.warnings)


@pytest.mark.unit
def test_multi_env_default_and_explicit_selection() -> None:
    proj = FIXTURES_DIR / "pio_esp32s3_multi_env"

    default_info = detect_project(proj)
    assert default_info.selected_env == "esp32s3"
    assert default_info.board_family == "esp32s3"
    assert default_info.detected_flash_mb == 8

    explicit_info = detect_project(proj, selected_env="esp32dev")
    assert explicit_info.selected_env == "esp32dev"
    assert explicit_info.board_family == "esp32"
    assert explicit_info.detected_flash_mb == 4


@pytest.mark.unit
def test_extends_and_variable_interpolation_resolved_natively() -> None:
    proj = FIXTURES_DIR / "pio_esp32c3_extends"
    info = detect_project(proj)
    assert info.selected_env == "esp32c3"
    assert info.detected_platform == "espressif32"
    assert info.detected_framework == "arduino"
    assert info.board_family == "esp32c3"
    assert info.board_detection_confidence == "high"
    assert info.config_resolution == "complete"
    assert info.config_warnings == []

    env_obj = info.environments[0]
    assert "-DCORE_DEBUG_LEVEL=1" in env_obj.build_flags
    assert "-DARDUINO_USB_CDC_ON_BOOT=1" in env_obj.build_flags


@pytest.mark.unit
def test_extends_cycle_protection_does_not_hang(tmp_path: Path) -> None:
    proj = _make_pio_project(
        tmp_path,
        """
[base_a]
extends = base_b
platform = espressif32

[base_b]
extends = base_a
framework = arduino

[env:cyclic]
extends = base_a
board = esp32dev
""",
    )
    info = detect_project(proj)
    assert info.selected_env == "cyclic"
    assert info.detected_platform == "espressif32"
    assert info.detected_framework == "arduino"
    assert info.board_family == "esp32"


@pytest.mark.unit
def test_unresolved_interpolation_uses_pio_cli_fallback_when_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _make_pio_project(
        tmp_path,
        """
[env:dyn]
platform = espressif32
board = ${sysenv.EUFI_UNSET_BOARD_VAR}
framework = arduino
build_flags = ${sysenv.EUFI_UNSET_FLAGS_VAR}
""",
    )
    monkeypatch.setattr(
        detector,
        "_run_pio_project_config",
        lambda root, timeout_seconds=8: {
            "env:dyn": {
                "platform": "espressif32",
                "board": "esp32-s3-devkitc-1",
                "framework": ["arduino"],
                "build_flags": ["-DFROM_PIO_CLI=1"],
            }
        },
    )

    info = detect_project(proj)
    assert info.config_resolution == "pio_cli"
    assert info.config_warnings == []
    assert info.detected_board == "esp32-s3-devkitc-1"
    assert info.board_family == "esp32s3"
    assert info.board_detection_confidence == "high"
    assert "-DFROM_PIO_CLI=1" in info.environments[0].build_flags


@pytest.mark.unit
def test_unresolved_interpolation_marks_partial_when_pio_cli_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _make_pio_project(
        tmp_path,
        """
[env:dyn]
platform = espressif32
board = ${sysenv.EUFI_UNSET_BOARD_VAR}
framework = arduino
""",
    )
    monkeypatch.setattr(detector, "_run_pio_project_config", lambda root, timeout_seconds=8: None)

    info = detect_project(proj)
    assert info.config_resolution == "partial"
    assert info.config_warnings
    assert info.board_family == "unknown"

    diag = diagnose_project(info)
    assert any(i.code == "PIO_CONFIG_PARTIAL" for i in diag.warnings)


@pytest.mark.unit
def test_extra_configs_marks_partial_when_pio_cli_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _make_pio_project(
        tmp_path,
        """
[platformio]
extra_configs = extra.ini

[env:main]
platform = espressif32
board = esp32dev
framework = arduino
""",
    )
    monkeypatch.setattr(detector, "_run_pio_project_config", lambda root, timeout_seconds=8: None)

    info = detect_project(proj)
    assert info.config_resolution == "partial"
    assert any("extra_configs" in w for w in info.config_warnings)
    diag = diagnose_project(info)
    assert any(i.code == "PIO_CONFIG_PARTIAL" for i in diag.warnings)


@pytest.mark.unit
def test_esp8266_gets_separate_limited_profile() -> None:
    proj = FIXTURES_DIR / "pio_esp8266_arduino"
    info = detect_project(proj)
    assert info.board_family == "esp8266"
    assert info.board_detection_source == "board_id_registry"
    assert info.board_detection_confidence == "high"

    diag = diagnose_project(info)
    assert diag.compatible is False
    assert any(i.code == "PLAT_ESP8266_LIMITED" for i in diag.errors)
    assert diag.capabilities["nvs_supported"] is False
    assert diag.capabilities["ble_supported"] is False
    assert diag.capabilities["nat_routing_enabled"] is False


@pytest.mark.unit
def test_identify_board_empty_string_is_unresolved() -> None:
    assert identify_board("") == ("unknown", "unresolved", "none", None)
    assert identify_board("   ") == ("unknown", "unresolved", "none", None)
