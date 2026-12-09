"""Tests for Phase 5A: `eufi doctor` environment & project health check and GUI health endpoint."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from installer.cli import main as cli_main
from installer.core import doctor as doctor_mod
from installer.core.doctor import run_doctor
from installer.core.journal import OperationJournal
from installer.gui.app import DesktopApi


@pytest.mark.unit
def test_run_doctor_environment_healthy_and_missing_pio_warns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(doctor_mod, "find_pio_executable", lambda: None)
    rep = run_doctor(check_pio_version=False)
    assert rep.healthy is True
    by_id = {c.id: c for c in rep.checks}
    assert by_id["python_runtime"].status == "ok"
    assert by_id["platformio_cli"].status == "warning"
    assert by_id["catalog_integrity"].status == "ok"
    assert by_id["disk_space"].status in {"ok", "warning"}


@pytest.mark.unit
def test_run_doctor_detects_corrupted_state_and_incomplete_operations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor_mod, "find_pio_executable", lambda: None)

    # Corrupted state.json
    eufi_dir = tmp_path / ".eufi"
    eufi_dir.mkdir(parents=True)
    (eufi_dir / "state.json").write_text("{truncated", encoding="utf-8")

    # Interrupted operation
    j = OperationJournal(tmp_path, "install-20261208T211000Z-12345678", "install")
    j.start("write")

    rep = run_doctor(tmp_path, check_pio_version=False)
    assert rep.healthy is False
    by_id = {c.id: c for c in rep.checks}
    assert by_id["project_state"].status == "error"
    assert by_id["incomplete_operations"].status == "warning"


@pytest.mark.unit
def test_run_doctor_nonexistent_project_returns_unhealthy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor_mod, "find_pio_executable", lambda: None)
    missing = tmp_path / "does_not_exist"
    rep = run_doctor(missing, check_pio_version=False)
    assert rep.healthy is False
    by_id = {c.id: c for c in rep.checks}
    assert by_id["project_dir"].status == "error"


@pytest.mark.unit
def test_cli_doctor_json_and_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor_mod, "find_pio_executable", lambda: None)

    rc_ok = cli_main(["doctor", str(tmp_path), "--json"])
    out_ok = json.loads(capsys.readouterr().out)
    assert rc_ok == 0
    assert out_ok["healthy"] is True

    rc_bad = cli_main(["doctor", str(tmp_path / "missing_dir"), "--json"])
    out_bad = json.loads(capsys.readouterr().out)
    assert rc_bad == 2
    assert out_bad["healthy"] is False


@pytest.mark.unit
def test_desktop_api_run_health_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor_mod, "find_pio_executable", lambda: None)
    api = DesktopApi()
    res = api.run_health_check(str(tmp_path))
    assert res["ok"] is True
    assert res["report"]["healthy"] is True
    assert any(c["id"] == "catalog_integrity" for c in res["report"]["checks"])
