"""Tests for Phase 3A: unified EufiError contract, exception classification, redacted .eufi/logs, CLI/GUI errors."""

from __future__ import annotations

import errno
import json
from pathlib import Path

import pytest

from installer.cli import main as cli_main
from installer.core.engine import InstallerEngine, StateError
from installer.core.operation_logger import OperationLogger, list_operation_logs, read_operation_log
from installer.core.paths import PathValidationError
from installer.gui.app import DesktopApi
from installer.models.errors import (
    DISK_FULL,
    EufiError,
    FILE_LOCKED,
    INVALID_OPTIONS,
    MODULE_INCOMPATIBLE,
    PACKAGE_FILE_MISSING,
    PATH_OUTSIDE_ROOT,
    PERMISSION_DENIED,
    PIO_TIMEOUT,
    PROJECT_NOT_FOUND,
    STATE_CORRUPTED,
    UNKNOWN_ERROR,
    classify_exception,
)


def _make_pio_project(tmp_path: Path, platform: str = "espressif32", board: str = "esp32dev") -> Path:
    (tmp_path / "platformio.ini").write_text(
        f"[env:main]\nplatform = {platform}\nboard = {board}\nframework = arduino\n",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src" / "main.cpp").write_text("void setup(){}\nvoid loop(){}\n", encoding="utf-8")
    return tmp_path


@pytest.mark.unit
def test_classify_exception_maps_known_exceptions_to_stable_codes() -> None:
    assert classify_exception(PathValidationError("../evil")).code == PATH_OUTSIDE_ROOT
    assert classify_exception(StateError("bad json")).code == STATE_CORRUPTED
    assert classify_exception(FileNotFoundError("no dir"), operation_stage="detect").code == PROJECT_NOT_FOUND
    assert classify_exception(FileNotFoundError("missing.h"), operation_stage="write").code == PACKAGE_FILE_MISSING
    assert classify_exception(TimeoutError("timed out")).code == PIO_TIMEOUT
    assert classify_exception(ValueError("bad option")).code == INVALID_OPTIONS
    assert classify_exception(RuntimeError("boom")).code == UNKNOWN_ERROR

    enospc = OSError(errno.ENOSPC, "No space left on device")
    assert classify_exception(enospc).code == DISK_FULL

    denied = PermissionError("Access denied")
    assert classify_exception(denied).code == PERMISSION_DENIED

    locked = PermissionError("The process cannot access the file because it is being used by another process")
    assert classify_exception(locked).code == FILE_LOCKED


@pytest.mark.unit
def test_eufi_error_redacts_secrets_automatically() -> None:
    err = EufiError(
        code=UNKNOWN_ERROR,
        category="internal",
        severity="error",
        message="Failed connecting with password=SuperSecret123",
        details="Authorization: Bearer tok_live_abc987654321",
        probable_cause='wifi_pass="MyWifiPass99"',
        suggested_action="Retry without token=xyz123secret",
    )
    d = err.to_dict()
    serialized = json.dumps(d)
    assert "SuperSecret123" not in serialized
    assert "tok_live_abc987654321" not in serialized
    assert "MyWifiPass99" not in serialized
    assert "xyz123secret" not in serialized
    assert "[REDACTED]" in serialized


@pytest.mark.unit
def test_operation_logger_persists_redacted_json_and_blocks_traversal(tmp_path: Path) -> None:
    log = OperationLogger(tmp_path, "install")
    log.set_metadata(wifi_pass="TopSecretWifi!", board="esp32dev")
    log.record_stage("detect", "ok", "Using token=secret_tok_999")
    log.record_warning("ap_pass=HideMe123")
    log.record_error(
        EufiError(
            code=PIO_TIMEOUT,
            category="toolchain",
            severity="error",
            message="Build timed out",
            details="Authorization: Bearer secret_bearer_42",
            operation_stage="build",
        )
    )
    rel = log.flush(success=False, mutated_project=False)
    assert rel.startswith(".eufi/logs/install-")
    assert (tmp_path / rel).is_file()

    raw_text = (tmp_path / rel).read_text(encoding="utf-8")
    assert "TopSecretWifi!" not in raw_text
    assert "secret_tok_999" not in raw_text
    assert "HideMe123" not in raw_text
    assert "secret_bearer_42" not in raw_text

    listed = list_operation_logs(tmp_path)
    assert len(listed) == 1
    assert listed[0]["operation_id"] == log.operation_id
    assert listed[0]["error_count"] == 1

    loaded = read_operation_log(tmp_path, log.operation_id)
    assert loaded["diagnostic_id"] == log.diagnostic_id
    assert loaded["errors"][0]["code"] == PIO_TIMEOUT

    with pytest.raises(PathValidationError):
        read_operation_log(tmp_path, "../../outside")


@pytest.mark.integration
def test_engine_install_records_operation_id_and_logs_on_success_and_pre_mutation_failure(
    tmp_path: Path,
) -> None:
    # 1. Pre-mutation failure (incompatible board)
    avr_dir = tmp_path / "avr"
    avr_dir.mkdir()
    _make_pio_project(avr_dir, platform="atmelavr", board="uno")

    engine = InstallerEngine()
    fail_rep = engine.install(avr_dir, selected_modules=["eufi-core"])
    assert fail_rep.success is False
    assert fail_rep.mutated_project is False
    assert fail_rep.operation_id.startswith("install-")
    assert fail_rep.diagnostic_id.startswith("diag-")
    assert fail_rep.structured_errors
    assert fail_rep.structured_errors[0]["code"] == MODULE_INCOMPATIBLE
    assert fail_rep.log_path and (avr_dir / fail_rep.log_path).is_file()

    # 2. Successful install
    esp_dir = tmp_path / "esp"
    esp_dir.mkdir()
    _make_pio_project(esp_dir)
    ok_rep = engine.install(esp_dir, selected_modules=["eufi-core"])
    assert ok_rep.success is True
    assert ok_rep.mutated_project is True
    assert ok_rep.operation_stage == "complete"
    assert ok_rep.log_path and (esp_dir / ok_rep.log_path).is_file()


@pytest.mark.unit
def test_desktop_api_returns_structured_error_info_on_exception(tmp_path: Path) -> None:
    api = DesktopApi()
    res = api.preview_install(str(tmp_path), selected_modules=["nonexistent-module-xyz"])
    assert res["ok"] is False
    assert "error_info" in res
    assert res["error_info"]["code"] == INVALID_OPTIONS
    assert res["error_info"]["operation_stage"] == "preview"
    assert res["diagnostic_id"].startswith("diag-")


@pytest.mark.unit
def test_cli_structured_error_output_and_verbose_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Default (non-verbose): clean structured summary, no traceback
    code = cli_main(["preview", str(tmp_path), "-m", "nonexistent-module-xyz"])
    captured = capsys.readouterr()
    assert code == 2
    assert f"[{INVALID_OPTIONS}]" in captured.err
    assert "Traceback" not in captured.err

    # Verbose: includes traceback
    code_v = cli_main(["--verbose", "preview", str(tmp_path), "-m", "nonexistent-module-xyz"])
    captured_v = capsys.readouterr()
    assert code_v == 2
    assert "Traceback" in captured_v.err

    # JSON error output
    code_j = cli_main(["preview", str(tmp_path), "-m", "nonexistent-module-xyz", "--json"])
    captured_j = capsys.readouterr()
    assert code_j == 2
    parsed = json.loads(captured_j.out)
    assert parsed["ok"] is False
    assert parsed["error_info"]["code"] == INVALID_OPTIONS
