"""Mandatory Phase 2A tests: 3-state per-module compatibility, min_flash_mb, capabilities, and blocking gate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from installer.core.catalog import ModuleCatalog, default_packages_dir
from installer.core.detector import detect_project
from installer.core.diagnostics import diagnose_project
from installer.core.engine import InstallerEngine
from installer.models.package import (
    COMPAT_COMPATIBLE,
    COMPAT_INCOMPATIBLE,
    COMPAT_UNKNOWN,
)
from installer.models.project import ProjectInfo


def _make_pio_project(root: Path, ini_content: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "platformio.ini").write_text(ini_content, encoding="utf-8")
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "main.cpp").write_text(
        "#include <Arduino.h>\nvoid setup(){}\nvoid loop(){}\n", encoding="utf-8"
    )
    return root


@pytest.mark.unit
@pytest.mark.parametrize(
    ("family", "board", "expected_status"),
    [
        ("esp32", "esp32dev", COMPAT_COMPATIBLE),
        ("esp32s2", "esp32-s2-saola-1", COMPAT_COMPATIBLE),
        ("esp32s3", "esp32-s3-devkitc-1", COMPAT_COMPATIBLE),
        ("esp32c3", "esp32-c3-devkitm-1", COMPAT_COMPATIBLE),
        ("esp32h2", "esp32-h2-devkitm-1", COMPAT_INCOMPATIBLE),
        ("esp8266", "nodemcuv2", COMPAT_INCOMPATIBLE),
        ("unknown", "mystery_board_xyz", COMPAT_UNKNOWN),
    ],
)
def test_three_state_compatibility_across_families_and_unknown_board(
    family: str, board: str, expected_status: str
) -> None:
    catalog = ModuleCatalog()
    wifi_mod = catalog.get("eufi-wifi")
    project = ProjectInfo(
        root_path=".",
        name="fixture",
        project_type="platformio",
        detected_platform="espressif32" if family != "esp8266" else "espressif8266",
        detected_board=board,
        detected_framework="arduino",
        board_family=family,
        detected_flash_mb=4 if family != "unknown" else None,
    )
    caps = {"supported_platform": True, "nvs_supported": True}
    res = catalog.evaluate_compatibility(wifi_mod, project, capabilities=caps)
    assert res.status == expected_status


@pytest.mark.unit
@pytest.mark.parametrize(
    ("flash_mb", "expected_status"),
    [
        (2, COMPAT_INCOMPATIBLE),
        (4, COMPAT_COMPATIBLE),
        (8, COMPAT_COMPATIBLE),
        (None, COMPAT_UNKNOWN),
    ],
)
def test_min_flash_mb_below_equal_above_and_unknown(
    flash_mb: int | None, expected_status: str
) -> None:
    catalog = ModuleCatalog()
    core_mod = catalog.get("eufi-core")
    project = ProjectInfo(
        root_path=".",
        name="flash_test",
        project_type="platformio",
        detected_platform="espressif32",
        detected_board="custom_esp32_unknown_flash",
        detected_framework="arduino",
        board_family="esp32",
        detected_flash_mb=flash_mb,
    )
    res = catalog.evaluate_compatibility(core_mod, project, capabilities={"nvs_supported": True})
    assert res.status == expected_status


@pytest.mark.unit
def test_invalid_and_contradictory_manifest_compatibility_fields_rejected(tmp_path: Path) -> None:
    pkg_dir = tmp_path / "bad-compat"
    (pkg_dir / "src").mkdir(parents=True)
    (pkg_dir / "src" / "a.h").write_text("#pragma once\n", encoding="utf-8")
    (pkg_dir / "manifest.json").write_text(
        json.dumps(
            {
                "id": "bad-compat",
                "name": "Bad Compat",
                "version": "1.0.0",
                "description": "Invalid compat manifest",
                "category": "test",
                "trust_level": "official",
                "compatibility": {
                    "platforms": ["espressif32"],
                    "frameworks": ["arduino"],
                    "boards": ["esp32dev"],
                    "exclude_boards": ["esp32dev"],
                    "required_capabilities": ["quantum_drive"],
                    "min_flash_mb": -4,
                },
                "files": [{"source": "src/a.h", "target": "lib/eufi/a.h"}],
            }
        ),
        encoding="utf-8",
    )

    catalog = ModuleCatalog([default_packages_dir(), tmp_path])
    mod = catalog.get("bad-compat")
    assert mod.verified is False
    assert any("min_flash_mb" in w for w in mod.verification_warnings)
    assert any("Contradictory" in w for w in mod.verification_warnings)
    assert any("quantum_drive" in w for w in mod.verification_warnings)

    proj = ProjectInfo(
        root_path=".",
        name="p",
        project_type="platformio",
        detected_platform="espressif32",
        detected_board="esp32dev",
        detected_framework="arduino",
        board_family="esp32",
        detected_flash_mb=4,
    )
    res = catalog.evaluate_compatibility(mod, proj)
    assert res.status == COMPAT_INCOMPATIBLE


@pytest.mark.integration
def test_incompatible_module_blocks_install_even_when_base_project_is_globally_compatible(
    tmp_path: Path,
) -> None:
    """Gate Phase 2A: huge_app.csv disables OTA -> project is globally compatible, eufi-wifi succeeds, eufi-ota MUST block."""
    proj = _make_pio_project(
        tmp_path / "proj_no_ota",
        """[env:esp32dev]
platform = espressif32
board = esp32dev
framework = arduino
board_build.partitions = huge_app.csv
""",
    )
    info = detect_project(proj)
    diag = diagnose_project(info)
    assert diag.compatible is True
    assert diag.capabilities["ota_supported"] is False

    engine = InstallerEngine()

    # 1. Compatible module (eufi-wifi) proceeds and installs cleanly
    wifi_plan = engine.preview_install(proj, selected_modules=["eufi-wifi"])
    assert wifi_plan.can_proceed is True

    # 2. Incompatible module (eufi-ota) MUST be blocked even with allow_unknown_compatibility=True
    ota_plan = engine.preview_install(
        proj,
        selected_modules=["eufi-ota"],
        allow_unknown_compatibility=True,
        overwrite_conflicts=True,
    )
    assert ota_plan.can_proceed is False
    assert any("MODULE_INCOMPATIBLE" in c.reason for c in ota_plan.conflicts)

    ota_rep = engine.install(
        proj,
        selected_modules=["eufi-ota"],
        allow_unknown_compatibility=True,
        overwrite_conflicts=True,
    )
    assert ota_rep.success is False
    assert ota_rep.backup_id == ""


@pytest.mark.integration
def test_unknown_compatibility_blocked_by_default_and_allowed_in_advanced_mode(
    tmp_path: Path,
) -> None:
    proj = _make_pio_project(
        tmp_path / "proj_unknown_flash",
        """[env:custom]
platform = espressif32
board = custom_esp32_clone_v9
framework = arduino
""",
    )
    engine = InstallerEngine()

    # Default mode blocks UNKNOWN flash size instead of silently claiming compatible
    plan_default = engine.preview_install(proj, selected_modules=["eufi-wifi"])
    assert plan_default.can_proceed is False
    assert any("COMPATIBILITY_UNKNOWN" in c.reason for c in plan_default.conflicts)

    # Advanced mode allows proceeding with explicit warning
    plan_adv = engine.preview_install(
        proj, selected_modules=["eufi-wifi"], allow_unknown_compatibility=True
    )
    assert plan_adv.can_proceed is True
    assert any("UNKNOWN compatibility" in w for w in plan_adv.warnings)
