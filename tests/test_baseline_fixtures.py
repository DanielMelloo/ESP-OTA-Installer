"""Baseline fixture smoke tests (Phase 0A) — pure Python, no network or PlatformIO CLI required."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from installer.cli import main as cli_main
from installer.core.backup import list_backups
from installer.core.detector import detect_project
from installer.core.diagnostics import diagnose_project
from installer.core.engine import InstallerEngine

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"
EXAMPLE_DIR = REPO_ROOT / "examples" / "esp32-pio-sample"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("fixture_name", "expected_type", "expected_family"),
    [
        ("pio_esp32dev_arduino", "platformio", "esp32"),
        ("pio_esp32s3_multi_env", "platformio", "esp32s3"),
        ("pio_esp32c3_extends", "platformio", "esp32c3"),
        ("pio_esp32_no_ota", "platformio", "esp32"),
        ("pio_esp8266_arduino", "platformio", "esp8266"),
        ("pio_unknown_board", "platformio", "unknown"),
    ],
)
def test_baseline_fixtures_detect_cleanly(
    fixture_name: str, expected_type: str, expected_family: str
) -> None:
    proj_dir = FIXTURES_DIR / fixture_name
    assert proj_dir.is_dir(), f"Missing fixture: {proj_dir}"
    info = detect_project(proj_dir)
    assert info.project_type == expected_type
    assert info.board_family == expected_family
    diag = diagnose_project(info)
    assert isinstance(diag.compatible, bool)


@pytest.mark.integration
def test_baseline_example_full_cli_lifecycle_and_idempotency(tmp_path: Path) -> None:
    """Verify inspect -> diagnose -> preview -> install -> idempotent reinstall -> uninstall -> restore."""
    work = tmp_path / "esp32-pio-sample"
    shutil.copytree(EXAMPLE_DIR, work)

    assert cli_main(["inspect", str(work)]) == 0
    assert cli_main(["diagnose", str(work)]) == 0
    assert cli_main(["preview", str(work), "-m", "eufi-wifi", "eufi-ap"]) == 0
    assert cli_main(["install", str(work), "-m", "eufi-wifi", "eufi-ap"]) == 0

    # Idempotent second install must create/update/patch zero files
    engine = InstallerEngine()
    second = engine.install(work, selected_modules=["eufi-wifi", "eufi-ap"])
    assert second.success is True
    assert second.created_files == []
    assert second.updated_files == []
    assert second.patched_files == []

    # Uninstall all installed modules
    assert cli_main(["uninstall", str(work), "-m", "eufi-wifi", "eufi-ap", "eufi-core"]) == 0
    assert not (work / "lib" / "eufi" / "EufiFramework.h").exists()

    # Restore from the pre-uninstall backup (should bring lib/eufi back)
    backups = list_backups(work)
    pre_uninstall = next(b for b in backups if "pre-uninstall" in b.reason)
    assert cli_main(["restore", str(work), pre_uninstall.backup_id]) == 0
    assert (work / "lib" / "eufi" / "EufiFramework.h").is_file()
