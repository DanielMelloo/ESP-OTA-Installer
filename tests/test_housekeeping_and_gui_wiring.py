"""Tests for journal/log pruning, uninstall journal/logging, and GUI bridge wiring (fingerprint + resolve)."""

from __future__ import annotations

from pathlib import Path

import pytest

from installer.core.engine import InstallerEngine
from installer.core.journal import (
    OperationJournal,
    find_incomplete_operations,
    list_operations,
    prune_old_operations,
)
from installer.core.operation_logger import OperationLogger, list_operation_logs, prune_old_logs
from installer.gui.app import DesktopApi
from installer.models.errors import CONFLICT_DETECTED


def _make_pio_project(tmp_path: Path) -> Path:
    (tmp_path / "platformio.ini").write_text(
        "[env:main]\nplatform = espressif32\nboard = esp32dev\nframework = arduino\n",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src" / "main.cpp").write_text("void setup(){}\nvoid loop(){}\n", encoding="utf-8")
    return tmp_path


@pytest.mark.unit
def test_prune_old_operations_keeps_latest_and_never_deletes_in_progress(tmp_path: Path) -> None:
    # Create 5 finished operations and 1 in_progress operation
    for i in range(5):
        j = OperationJournal(tmp_path, f"install-20261208T21000{i}Z-aaaa000{i}", "install")
        j.start("backup")
        j.finish("completed", stage="complete", install_status="succeeded")

    stuck = OperationJournal(tmp_path, "install-20261208T200000Z-stuck001", "install")
    stuck.start("write")

    removed = prune_old_operations(tmp_path, keep_latest=2)
    assert removed == 3
    ops = list_operations(tmp_path)
    # 2 newest completed + 1 in_progress (must NEVER be pruned)
    assert len(ops) == 3
    assert len(find_incomplete_operations(tmp_path)) == 1
    assert find_incomplete_operations(tmp_path)[0].operation_id == "install-20261208T200000Z-stuck001"


@pytest.mark.unit
def test_prune_old_logs_keeps_newest_n(tmp_path: Path) -> None:
    for i in range(6):
        lg = OperationLogger(tmp_path, "install", operation_id=f"install-20261208T21000{i}Z-bbbb000{i}")
        lg.flush(success=True)

    removed = prune_old_logs(tmp_path, keep_latest=2)
    assert removed == 4
    remaining = list_operation_logs(tmp_path)
    assert len(remaining) == 2


@pytest.mark.integration
def test_uninstall_records_journal_and_redacted_operation_log(tmp_path: Path) -> None:
    proj = _make_pio_project(tmp_path)
    engine = InstallerEngine()
    inst = engine.install(proj, selected_modules=["eufi-core"])
    assert inst.success is True

    uninst = engine.uninstall(proj, module_ids=["eufi-core"])
    assert uninst.success is True
    assert uninst.operation_id.startswith("uninstall-")
    assert uninst.diagnostic_id.startswith("diag-")
    assert uninst.install_status == "succeeded"
    assert uninst.log_path and (proj / uninst.log_path).is_file()

    ops = list_operations(proj)
    assert any(op.operation == "uninstall" and op.status == "completed" for op in ops)
    assert find_incomplete_operations(proj) == []


@pytest.mark.integration
def test_desktop_api_enforces_plan_fingerprint_and_resolves_incomplete_op(tmp_path: Path) -> None:
    proj = _make_pio_project(tmp_path)
    api = DesktopApi()

    prev = api.preview_install(str(proj), selected_modules=["eufi-core"])
    assert prev["ok"] is True
    fp = prev["plan"]["plan_fingerprint"]

    # Concurrent edit after preview
    (proj / "src" / "main.cpp").write_text("// changed\nvoid setup(){}\nvoid loop(){}\n", encoding="utf-8")
    blocked = api.run_install(
        str(proj),
        selected_modules=["eufi-core"],
        expected_plan_fingerprint=fp,
    )
    assert blocked["ok"] is True
    assert blocked["report"]["success"] is False
    assert blocked["report"]["install_status"] == "blocked"
    assert blocked["report"]["structured_errors"][0]["code"] == CONFLICT_DETECTED

    # Incomplete operation resolved via DesktopApi
    j = OperationJournal(proj, "install-20261208T212000Z-ccdd0011", "install")
    j.start("write")
    assert len(api.analyze_project(str(proj))["incomplete_operations"]) == 1

    res = api.resolve_incomplete_operation(str(proj), "install-20261208T212000Z-ccdd0011", "abandoned")
    assert res["ok"] is True
    assert res["operation"]["status"] == "abandoned"
    assert api.analyze_project(str(proj))["incomplete_operations"] == []
