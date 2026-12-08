"""Tests for Phase 2C: real ESP32 partition CSV parsing, validation, and OTA readiness."""

from __future__ import annotations

from pathlib import Path

import pytest

from installer.core.catalog import ModuleCatalog
from installer.core.detector import detect_project
from installer.core.diagnostics import diagnose_project
from installer.core.engine import InstallerEngine
from installer.core.partitions import analyze_partitions, parse_partition_csv, parse_partition_size
from installer.models.package import COMPAT_COMPATIBLE, COMPAT_INCOMPATIBLE, COMPAT_UNKNOWN


def _make_pio_project(
    tmp_path: Path,
    partitions: str = "",
    board: str = "esp32dev",
    csv_name: str | None = None,
    csv_content: str | None = None,
) -> Path:
    lines = [
        "[env:esp32dev]",
        "platform = espressif32",
        f"board = {board}",
        "framework = arduino",
    ]
    if partitions:
        lines.append(f"board_build.partitions = {partitions}")
    (tmp_path / "platformio.ini").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src" / "main.cpp").write_text("void setup(){}\nvoid loop(){}\n", encoding="utf-8")
    if csv_name and csv_content is not None:
        p = tmp_path / csv_name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(csv_content, encoding="utf-8")
    return tmp_path


VALID_OTA_CSV = """
# Name,   Type, SubType, Offset,   Size, Flags
nvs,      data, nvs,     0x9000,   0x5000,
otadata,  data, ota,     0xe000,   0x2000,
app0,     app,  ota_0,   0x10000,  0x140000,
app1,     app,  ota_1,   0x150000, 1280K,
spiffs,   data, spiffs,  0x290000, 0x160000,
"""

AUTO_OFFSET_OTA_CSV = """
# Name,   Type, SubType, Offset, Size, Flags
nvs,      data, nvs,     ,       20K,
otadata,  data, ota,     ,       8K,
app0,     app,  ota_0,   ,       1536K,
app1,     app,  ota_1,   ,       1536K,
"""


@pytest.mark.unit
def test_parse_partition_size_formats() -> None:
    assert parse_partition_size("0x10000") == 65536
    assert parse_partition_size("1280K") == 1280 * 1024
    assert parse_partition_size("1M") == 1024 * 1024
    assert parse_partition_size("8192") == 8192
    with pytest.raises(ValueError):
        parse_partition_size("not_a_size")


@pytest.mark.unit
def test_valid_custom_ota_csv_is_compatible_and_extracts_app_kb(tmp_path: Path) -> None:
    proj = _make_pio_project(
        tmp_path,
        partitions="partitions_custom.csv",
        csv_name="partitions_custom.csv",
        csv_content=VALID_OTA_CSV,
    )
    info = detect_project(proj)
    assert info.detected_app_partition_kb == 1280

    diag = diagnose_project(info)
    assert diag.capabilities["ota_supported"] is True
    assert diag.capabilities["ota_partition_status"] == "compatible"
    assert any(i.code == "OTA_READY" for i in diag.items)

    catalog = ModuleCatalog()
    ota_mod = catalog.get("eufi-ota")
    res = catalog.evaluate_compatibility(ota_mod, info, diag.capabilities)
    assert res.status == COMPAT_COMPATIBLE


@pytest.mark.unit
def test_valid_custom_csv_with_auto_aligned_offsets(tmp_path: Path) -> None:
    proj = _make_pio_project(
        tmp_path,
        partitions="auto.csv",
        csv_name="auto.csv",
        csv_content=AUTO_OFFSET_OTA_CSV,
    )
    analysis = analyze_partitions(proj, "auto.csv", flash_mb=4)
    assert analysis.status == "compatible"
    assert analysis.ota_supported is True
    assert analysis.has_otadata is True
    assert analysis.ota_app_slots == 2
    assert analysis.app_partition_kb == 1536


@pytest.mark.unit
def test_custom_csv_missing_otadata_is_incompatible_and_blocks_ota_module(tmp_path: Path) -> None:
    csv_no_otadata = """
nvs,    data, nvs,   0x9000,   0x5000,
app0,   app,  ota_0, 0x10000,  0x140000,
app1,   app,  ota_1, 0x150000, 0x140000,
"""
    proj = _make_pio_project(
        tmp_path,
        partitions="no_otadata.csv",
        csv_name="no_otadata.csv",
        csv_content=csv_no_otadata,
    )
    info = detect_project(proj)
    diag = diagnose_project(info)
    assert diag.capabilities["ota_supported"] is False
    assert any(i.code == "OTA_PARTITION_INCOMPATIBLE" for i in diag.warnings)

    catalog = ModuleCatalog()
    res = catalog.evaluate_compatibility(catalog.get("eufi-ota"), info, diag.capabilities)
    assert res.status == COMPAT_INCOMPATIBLE

    # Installing eufi-ota must be blocked by the compatibility gate
    engine = InstallerEngine()
    install_res = engine.install(proj, selected_modules=["eufi-ota"])
    assert install_res.success is False
    assert any("eufi-ota" in e for e in install_res.errors)


@pytest.mark.unit
def test_custom_csv_with_single_ota_slot_is_incompatible(tmp_path: Path) -> None:
    csv_one_slot = """
nvs,     data, nvs,   0x9000,  0x5000,
otadata, data, ota,   0xe000,  0x2000,
app0,    app,  ota_0, 0x10000, 0x200000,
"""
    proj = _make_pio_project(
        tmp_path,
        partitions="one_slot.csv",
        csv_name="one_slot.csv",
        csv_content=csv_one_slot,
    )
    analysis = analyze_partitions(proj, "one_slot.csv", flash_mb=4)
    assert analysis.status == "incompatible"
    assert analysis.ota_supported is False
    assert analysis.ota_app_slots == 1
    assert analysis.error_code == "OTA_PARTITION_INCOMPATIBLE"


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_csv",
    [
        "",
        "only_two, columns\n",
        "nvs, badtype, nvs, 0x9000, 0x5000,\n",
        "nvs, data, nvs, 0x9000, 0,\n",
        "nvs, data, nvs, 0x9000, bogus,\n",
        "dup, data, nvs, 0x9000, 0x5000,\ndup, data, ota, 0xe000, 0x2000,\n",
    ],
)
def test_malformed_partition_csv_rejected(tmp_path: Path, bad_csv: str) -> None:
    proj = _make_pio_project(
        tmp_path,
        partitions="bad.csv",
        csv_name="bad.csv",
        csv_content=bad_csv,
    )
    info = detect_project(proj)
    diag = diagnose_project(info)
    assert diag.capabilities["ota_supported"] is False
    assert any(i.code == "OTA_PARTITION_MALFORMED" for i in diag.warnings)


@pytest.mark.unit
def test_overlapping_partitions_detected(tmp_path: Path) -> None:
    overlap_csv = """
nvs,     data, nvs,   0x9000,   0x5000,
otadata, data, ota,   0xe000,   0x2000,
app0,    app,  ota_0, 0x10000,  0x180000,
app1,    app,  ota_1, 0x100000, 0x140000,
"""
    proj = _make_pio_project(
        tmp_path,
        partitions="overlap.csv",
        csv_name="overlap.csv",
        csv_content=overlap_csv,
    )
    info = detect_project(proj)
    diag = diagnose_project(info)
    assert diag.capabilities["ota_supported"] is False
    assert any(i.code == "OTA_PARTITION_OVERLAP" for i in diag.warnings)


@pytest.mark.unit
def test_custom_csv_exceeding_flash_size_is_incompatible(tmp_path: Path) -> None:
    big_csv = """
nvs,     data, nvs,   0x9000,   0x5000,
otadata, data, ota,   0xe000,   0x2000,
app0,    app,  ota_0, 0x10000,  3M,
app1,    app,  ota_1, 0x310000, 3M,
"""
    proj = _make_pio_project(
        tmp_path,
        partitions="big.csv",
        board="esp32dev",  # 4 MB flash
        csv_name="big.csv",
        csv_content=big_csv,
    )
    analysis = analyze_partitions(proj, "big.csv", flash_mb=4)
    assert analysis.status == "incompatible"
    assert analysis.ota_supported is False
    assert any("exceeding detected flash" in msg for msg in analysis.issues)


@pytest.mark.unit
def test_partition_path_traversal_rejected(tmp_path: Path) -> None:
    proj = _make_pio_project(tmp_path, partitions="../../outside.csv")
    analysis = analyze_partitions(proj, "../../outside.csv", flash_mb=4)
    assert analysis.status == "incompatible"
    assert analysis.source == "invalid_path"
    assert analysis.error_code == "OTA_PARTITION_MALFORMED"


@pytest.mark.unit
def test_missing_custom_csv_returns_unknown_not_compatible(tmp_path: Path) -> None:
    proj = _make_pio_project(tmp_path, partitions="custom_missing_table.csv")
    info = detect_project(proj)
    diag = diagnose_project(info)
    assert diag.capabilities["ota_supported"] is None
    assert any(i.code == "OTA_PARTITION_NOT_FOUND" for i in diag.warnings)

    catalog = ModuleCatalog()
    res = catalog.evaluate_compatibility(catalog.get("eufi-ota"), info, diag.capabilities)
    assert res.status == COMPAT_UNKNOWN


@pytest.mark.unit
def test_unresolved_partition_variable_returns_unknown(tmp_path: Path) -> None:
    proj = _make_pio_project(tmp_path, partitions="${sysenv.EUFI_UNSET_PART_CSV}")
    info = detect_project(proj, allow_pio_config=False)
    diag = diagnose_project(info)
    assert diag.capabilities["ota_supported"] is None
    assert any(i.code == "OTA_PARTITION_UNKNOWN" for i in diag.warnings)

    catalog = ModuleCatalog()
    res = catalog.evaluate_compatibility(catalog.get("eufi-ota"), info, diag.capabilities)
    assert res.status == COMPAT_UNKNOWN


@pytest.mark.unit
@pytest.mark.parametrize(
    ("table", "flash_mb", "expected_status", "expected_app_kb"),
    [
        ("default.csv", 4, "compatible", 1280),
        ("min_spiffs.csv", 4, "compatible", 1920),
        ("default_8MB.csv", 8, "compatible", 3200),
        ("default_8MB.csv", 4, "incompatible", 3200),
        ("huge_app.csv", 4, "incompatible", 3072),
        ("no_ota.csv", 4, "incompatible", 2048),
    ],
)
def test_builtin_partition_tables(
    tmp_path: Path, table: str, flash_mb: int, expected_status: str, expected_app_kb: int
) -> None:
    analysis = analyze_partitions(tmp_path, table, flash_mb=flash_mb)
    assert analysis.status == expected_status
    assert analysis.app_partition_kb == expected_app_kb


@pytest.mark.unit
def test_implicit_default_with_unknown_flash_is_unknown(tmp_path: Path) -> None:
    analysis = analyze_partitions(tmp_path, "", flash_mb=None)
    assert analysis.status == "unknown"
    assert analysis.ota_supported is None
    assert analysis.error_code == "OTA_PARTITION_UNKNOWN"
