"""Tests for Phase 4A: transactional operation journal, crash detection, and install/build status separation."""

from __future__ import annotations

from pathlib import Path

import pytest

from installer.core import engine as engine_mod
from installer.core.detector import detect_project
from installer.core.diagnostics import diagnose_project
from installer.core.engine import InstallerEngine
from installer.core.journal import (
    OperationJournal,
    find_incomplete_operations,
    list_operations,
    mark_operation_resolved,
)
from installer.core.paths import PathValidationError
from installer.gui.app import DesktopApi


def _make_pio_project(tmp_path: Path, platform: str = "espressif32", board: str = "esp32dev") -> Path:
    (tmp_path / "platformio.ini").write_text(
        f"[env:main]\nplatform = {platform}\nboard = {board}\nframework = arduino\n",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src" / "main.cpp").write_text("void setup(){}\nvoid loop(){}\n", encoding="utf-8")
    return tmp_path


@pytest.mark.integration
def test_successful_install_completes_journal_with_no_incomplete_ops(tmp_path: Path) -> None:
    proj = _make_pio_project(tmp_path)
    engine = InstallerEngine()
    rep = engine.install(proj, selected_modules=["eufi-core"])

    assert rep.success is True
    assert rep.install_status == "succeeded"
    assert rep.build_status == "not_run"

    ops = list_operations(proj)
    assert len(ops) == 1
    assert ops[0].operation_id == rep.operation_id
    assert ops[0].status == "completed"
    assert ops[0].install_status == "succeeded"
    assert ops[0].build_status == "not_run"
    assert find_incomplete_operations(proj) == []


@pytest.mark.integration
def test_install_separates_install_succeeded_from_build_failed_and_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj_fail = tmp_path / "fail_build"
    proj_fail.mkdir()
    _make_pio_project(proj_fail)

    monkeypatch.setattr(
        engine_mod,
        "run_build_test",
        lambda *a, **kw: {"executed": True, "success": False, "returncode": 1, "output": "compile err"},
    )
    rep_fail = InstallerEngine().install(proj_fail, selected_modules=["eufi-core"], run_compile_test=True)
    assert rep_fail.success is True
    assert rep_fail.install_status == "succeeded"
    assert rep_fail.build_status == "failed"
    assert list_operations(proj_fail)[0].build_status == "failed"

    proj_cancel = tmp_path / "cancel_build"
    proj_cancel.mkdir()
    _make_pio_project(proj_cancel)
    monkeypatch.setattr(
        engine_mod,
        "run_build_test",
        lambda *a, **kw: {"executed": True, "success": False, "cancelled": True, "output": "cancelled"},
    )
    rep_cancel = InstallerEngine().install(proj_cancel, selected_modules=["eufi-core"], run_compile_test=True)
    assert rep_cancel.install_status == "succeeded"
    assert rep_cancel.build_status == "cancelled"


@pytest.mark.unit
def test_blocked_install_does_not_create_journal_entry(tmp_path: Path) -> None:
    proj = _make_pio_project(tmp_path, platform="atmelavr", board="uno")
    rep = InstallerEngine().install(proj, selected_modules=["eufi-core"])
    assert rep.success is False
    assert rep.install_status == "blocked"
    assert rep.build_status == "not_run"
    assert list_operations(proj) == []


@pytest.mark.unit
def test_interrupted_operation_detected_by_diagnostics_and_gui_and_resolvable(tmp_path: Path) -> None:
    proj = _make_pio_project(tmp_path)
    j = OperationJournal(proj, "install-20261208T210000Z-deadbeef", "install", modules=["eufi-core"])
    j.start("backup")
    j.advance("write", backup_id="20261208_210000_pre-install", mutated_project=True)
    # Simulate abrupt process crash: j.finish() is NEVER called!

    incomplete = find_incomplete_operations(proj)
    assert len(incomplete) == 1
    assert incomplete[0].stage == "write"
    assert incomplete[0].backup_id == "20261208_210000_pre-install"

    diag = diagnose_project(detect_project(proj))
    inc_warnings = [i for i in diag.warnings if i.code == "OP_INCOMPLETE_DETECTED"]
    assert len(inc_warnings) == 1
    assert "install-20261208T210000Z-deadbeef" in inc_warnings[0].message

    api = DesktopApi()
    analysis = api.analyze_project(str(proj))
    assert analysis["ok"] is True
    assert len(analysis["incomplete_operations"]) == 1

    resolved = mark_operation_resolved(proj, "install-20261208T210000Z-deadbeef", resolution="abandoned")
    assert resolved.status == "abandoned"
    assert find_incomplete_operations(proj) == []


@pytest.mark.unit
def test_mark_operation_resolved_rejects_path_traversal(tmp_path: Path) -> None:
    with pytest.raises(PathValidationError):
        mark_operation_resolved(tmp_path, "../../outside")
