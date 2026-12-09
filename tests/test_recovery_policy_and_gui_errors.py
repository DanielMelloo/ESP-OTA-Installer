"""Tests for Phase 3B: safe automatic recovery policy, bounded retry, and structured GUI bridge errors."""

from __future__ import annotations

from pathlib import Path

import pytest

from installer.core.recovery import evaluate_recovery, run_with_safe_retry
from installer.gui.app import DesktopApi
from installer.models.errors import (
    BACKUP_FAILED,
    COMPATIBILITY_UNKNOWN,
    CONFLICT_DETECTED,
    DISK_FULL,
    EufiError,
    FILE_LOCKED,
    INVALID_OPTIONS,
    MODULE_INCOMPATIBLE,
    PACKAGE_CHECKSUM_MISMATCH,
    PATH_OUTSIDE_ROOT,
    PERMISSION_DENIED,
    PIO_BUILD_FAILED,
    PIO_TIMEOUT,
    RESTORE_FAILED,
    SERIAL_PORT_BUSY,
    STATE_CORRUPTED,
    UNKNOWN_ERROR,
)


@pytest.mark.unit
@pytest.mark.parametrize("code", [SERIAL_PORT_BUSY, FILE_LOCKED])
def test_safe_auto_recovery_allowed_only_for_reversible_transient_errors(code: str) -> None:
    err = EufiError(code=code, category="filesystem", severity="error", message="Transient issue")
    decision = evaluate_recovery(err)
    assert decision.auto_allowed is True
    assert decision.action_id != "manual_intervention"
    assert decision.user_guidance


@pytest.mark.unit
@pytest.mark.parametrize(
    "code",
    [
        PATH_OUTSIDE_ROOT,
        MODULE_INCOMPATIBLE,
        COMPATIBILITY_UNKNOWN,
        CONFLICT_DETECTED,
        STATE_CORRUPTED,
        DISK_FULL,
        PERMISSION_DENIED,
        BACKUP_FAILED,
        RESTORE_FAILED,
        PACKAGE_CHECKSUM_MISMATCH,
        PIO_BUILD_FAILED,
        PIO_TIMEOUT,
        INVALID_OPTIONS,
        UNKNOWN_ERROR,
    ],
)
def test_destructive_or_security_errors_never_auto_recover(code: str) -> None:
    err = EufiError(code=code, category="security", severity="error", message="Blocked")
    decision = evaluate_recovery(err)
    assert decision.auto_allowed is False
    assert decision.action_id == "manual_intervention"
    assert decision.user_guidance


@pytest.mark.unit
def test_run_with_safe_retry_succeeds_after_transient_file_lock() -> None:
    calls = {"n": 0}

    def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 2:
            raise PermissionError("The process cannot access the file because it is being used by another process")
        return "ok"

    result, attempts = run_with_safe_retry(flaky, max_attempts=3, delay_seconds=0)
    assert result == "ok"
    assert attempts == 2


@pytest.mark.unit
def test_run_with_safe_retry_does_not_retry_non_transient_errors() -> None:
    calls = {"n": 0}

    def bad_perm() -> str:
        calls["n"] += 1
        raise PermissionError("Access is denied")

    with pytest.raises(PermissionError):
        run_with_safe_retry(bad_perm, max_attempts=3, delay_seconds=0)
    assert calls["n"] == 1


@pytest.mark.unit
def test_run_with_safe_retry_stops_at_max_attempts() -> None:
    calls = {"n": 0}

    def always_locked() -> str:
        calls["n"] += 1
        raise PermissionError("The process cannot access the file because it is being used by another process")

    with pytest.raises(PermissionError):
        run_with_safe_retry(always_locked, max_attempts=2, delay_seconds=0)
    assert calls["n"] == 2


@pytest.mark.unit
def test_desktop_api_backup_and_logs_endpoints_return_structured_errors(tmp_path: Path) -> None:
    api = DesktopApi()

    rest_res = api.restore_project_backup(str(tmp_path), "nonexistent-backup-id")
    assert rest_res["ok"] is False
    assert rest_res["error_info"]["code"] == RESTORE_FAILED
    assert rest_res["error_info"]["operation_stage"] == "restore"
    assert rest_res["diagnostic_id"].startswith("diag-")

    del_res = api.delete_project_backup(str(tmp_path), "nonexistent-backup-id")
    assert del_res["ok"] is False
    assert del_res["error_info"]["operation_stage"] == "backup"

    # Install into a valid project and verify get_operation_logs returns the persisted log
    (tmp_path / "platformio.ini").write_text(
        "[env:main]\nplatform = espressif32\nboard = esp32dev\nframework = arduino\n",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.cpp").write_text("void setup(){}\nvoid loop(){}\n", encoding="utf-8")

    inst = api.run_install(str(tmp_path), selected_modules=["eufi-core"])
    assert inst["ok"] is True
    logs_res = api.get_operation_logs(str(tmp_path))
    assert logs_res["ok"] is True
    assert len(logs_res["logs"]) >= 1
    assert logs_res["logs"][0]["operation"] == "install"
