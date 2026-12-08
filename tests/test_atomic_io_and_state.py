"""Mandatory Phase 1C tests: atomic file writes and state.json schema/migration/corruption handling."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from installer.core import atomic_io
from installer.core.atomic_io import atomic_write_bytes, atomic_write_text
from installer.core.engine import (
    CURRENT_STATE_SCHEMA_VERSION,
    StateError,
    inspect_project_state,
    load_project_state,
    save_project_state,
)
from installer.models.state import ProjectState


@pytest.mark.unit
def test_atomic_write_interrupted_before_replace_preserves_original_and_cleans_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "config.h"
    target.write_text("// ORIGINAL GOOD CONTENT\n", encoding="utf-8")

    def fail_fsync(fd: int) -> None:
        raise RuntimeError("Simulated power loss before os.replace")

    monkeypatch.setattr(atomic_io.os, "fsync", fail_fsync)

    with pytest.raises(RuntimeError, match="Simulated power loss"):
        atomic_write_text(target, "// NEW PARTIAL CONTENT\n")

    assert target.read_text(encoding="utf-8") == "// ORIGINAL GOOD CONTENT\n"
    assert list(tmp_path.glob("*.tmp")) == []


@pytest.mark.unit
def test_atomic_write_interrupted_at_replace_preserves_original_and_cleans_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "state.json"
    target.write_text('{"schema_version": 1}', encoding="utf-8")

    def fail_replace(src: Path, dst: Path) -> None:
        assert Path(src).is_file()  # Temp file was written before replace failed
        raise OSError("Simulated replace failure")

    monkeypatch.setattr(atomic_io.os, "replace", fail_replace)

    with pytest.raises(OSError, match="Simulated replace failure"):
        atomic_write_bytes(target, b'{"schema_version": 1, "updated": true}')

    assert target.read_text(encoding="utf-8") == '{"schema_version": 1}'
    assert list(tmp_path.glob("*.tmp")) == []


@pytest.mark.unit
def test_inspect_state_distinguishes_missing_empty_truncated_invalid_json(
    tmp_path: Path,
) -> None:
    # 1. Missing
    res_missing = inspect_project_state(tmp_path)
    assert res_missing.status == "missing"
    assert res_missing.state is not None
    assert res_missing.state.schema_version == CURRENT_STATE_SCHEMA_VERSION

    sp = tmp_path / ".eufi" / "state.json"
    sp.parent.mkdir(parents=True, exist_ok=True)

    # 2. Empty, truncated, and invalid JSON -> all classified as "corrupted"
    for label, content in [
        ("empty", ""),
        ("whitespace", "   \n  "),
        ("truncated", '{"schema_version": 1, "modules": {'),
        ("not_json", "this is not json"),
    ]:
        sp.write_text(content, encoding="utf-8")
        insp = inspect_project_state(tmp_path)
        assert insp.status == "corrupted", f"Expected corrupted for {label}"
        assert insp.state is None
        with pytest.raises(StateError) as exc_info:
            load_project_state(tmp_path)
        assert exc_info.value.code == "STATE_CORRUPTED"
        # Original file must NOT be silently overwritten
        assert sp.read_text(encoding="utf-8") == content


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_payload",
    [
        "[]",
        '{"schema_version": 99, "modules": {}, "generated_files": {}}',
        '{"schema_version": "1", "modules": {}, "generated_files": {}}',
        '{"schema_version": 1, "modules": "wrong", "generated_files": {}}',
        '{"schema_version": 1, "modules": {"eufi-core": {"managed_files": ["bad"]}}, "generated_files": {}}',
        '{"schema_version": 1, "modules": {}, "generated_files": ["bad"]}',
    ],
)
def test_inspect_state_rejects_invalid_schema_without_overwriting(
    tmp_path: Path, bad_payload: str
) -> None:
    sp = tmp_path / ".eufi" / "state.json"
    sp.parent.mkdir(parents=True, exist_ok=True)
    sp.write_text(bad_payload, encoding="utf-8")

    insp = inspect_project_state(tmp_path)
    assert insp.status == "invalid"
    assert insp.state is None
    with pytest.raises(StateError) as exc_info:
        load_project_state(tmp_path)
    assert exc_info.value.code == "STATE_INVALID"
    assert sp.read_text(encoding="utf-8") == bad_payload


@pytest.mark.unit
def test_legacy_v0_state_creates_backup_and_migrates_without_fabricating_fields(
    tmp_path: Path,
) -> None:
    sp = tmp_path / ".eufi" / "state.json"
    sp.parent.mkdir(parents=True, exist_ok=True)
    legacy_v0 = {
        "installer_version": "0.9.0",
        "selected_env": "esp32dev",
        "modules": {
            "eufi-core": {
                "module_id": "eufi-core",
                "version": "0.9.0",
                "installed_at": "2026-01-01T00:00:00Z",
                "managed_files": {"lib/eufi/EufiCore.h": "abc123"},
            }
        },
        "generated_files": {},
    }
    raw_v0 = json.dumps(legacy_v0, indent=2)
    sp.write_text(raw_v0, encoding="utf-8")

    insp = inspect_project_state(tmp_path, migrate=True)
    assert insp.status == "migrated"
    assert insp.state is not None
    assert insp.state.schema_version == CURRENT_STATE_SCHEMA_VERSION
    assert insp.state.selected_env == "esp32dev"
    assert set(insp.state.modules.keys()) == {"eufi-core"}
    # Pre-migration backup created verbatim
    bak = Path(insp.backup_path)
    assert bak.is_file()
    assert bak.read_text(encoding="utf-8") == raw_v0
    # Persisted state.json is now valid v1
    second = inspect_project_state(tmp_path)
    assert second.status == "valid"


@pytest.mark.unit
def test_save_project_state_failure_preserves_previous_valid_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s1 = ProjectState(selected_env="esp32dev")
    save_project_state(tmp_path, s1)
    before = (tmp_path / ".eufi" / "state.json").read_text(encoding="utf-8")

    def boom(src: Path, dst: Path) -> None:
        raise OSError("Simulated disk error during state save")

    monkeypatch.setattr(atomic_io.os, "replace", boom)
    s2 = ProjectState(selected_env="esp32s3")
    with pytest.raises(OSError, match="Simulated disk error"):
        save_project_state(tmp_path, s2)

    # Previous valid state.json must remain completely intact
    assert (tmp_path / ".eufi" / "state.json").read_text(encoding="utf-8") == before
    loaded = load_project_state(tmp_path)
    assert loaded.selected_env == "esp32dev"
