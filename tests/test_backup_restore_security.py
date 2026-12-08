"""Mandatory Phase 1B tests: ZIP validation, staging restore, pre-restore snapshot, and rollback."""

from __future__ import annotations

import json
import stat
import zipfile
from pathlib import Path

import pytest

from installer.core import backup as backup_mod
from installer.core.backup import (
    BackupIntegrityError,
    create_backup,
    list_backups,
    restore_backup,
)
from installer.core.paths import PathValidationError
from installer.core.security_audit import sha256_file


def _make_project(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "platformio.ini").write_text(
        "[env:esp32dev]\nplatform = espressif32\nboard = esp32dev\nframework = arduino\n",
        encoding="utf-8",
    )
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "main.cpp").write_text("// ORIGINAL V1\nvoid setup(){}\nvoid loop(){}\n", encoding="utf-8")
    return root


def _sync_archive_hash(project_root: Path, backup_id: str, clear_file_hashes: bool = True) -> None:
    """Update backup metadata JSON archive_sha256 so tests specifically hit ZIP member checks."""
    meta = project_root / ".eufi" / "backups" / f"{backup_id}.json"
    data = json.loads(meta.read_text(encoding="utf-8"))
    data["archive_sha256"] = sha256_file(Path(data["archive_path"]))
    if clear_file_hashes:
        data["file_hashes"] = {}
    meta.write_text(json.dumps(data, indent=2), encoding="utf-8")


@pytest.mark.integration
def test_valid_backup_and_staged_restore_creates_pre_restore_snapshot(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "proj_ok")
    bk = create_backup(proj, reason="v1")
    assert bk.archive_sha256 != ""
    assert "src/main.cpp" in bk.file_hashes

    # Modify project and add an extra file
    (proj / "src" / "main.cpp").write_text("// MODIFIED V2\n", encoding="utf-8")
    (proj / "extra.txt").write_text("temp", encoding="utf-8")

    restored = restore_backup(proj, bk.backup_id)
    assert restored.backup_id == bk.backup_id
    assert "// ORIGINAL V1" in (proj / "src" / "main.cpp").read_text(encoding="utf-8")
    assert not (proj / "extra.txt").exists()
    # Pre-restore snapshot must exist and previous backup must remain intact
    all_bks = list_backups(proj)
    assert len(all_bks) == 2
    assert any("pre-restore" in b.reason for b in all_bks)
    # Staging directory cleaned up
    assert not (proj / ".eufi" / "staging").exists()


@pytest.mark.unit
def test_restore_rejects_truncated_zip_without_modifying_project(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "proj_trunc")
    bk = create_backup(proj, reason="v1")
    (proj / "src" / "main.cpp").write_text("// CURRENT V2\n", encoding="utf-8")

    # Truncate archive
    raw = Path(bk.archive_path).read_bytes()
    Path(bk.archive_path).write_bytes(raw[: len(raw) // 2])
    _sync_archive_hash(proj, bk.backup_id)

    with pytest.raises(BackupIntegrityError):
        restore_backup(proj, bk.backup_id)
    assert (proj / "src" / "main.cpp").read_text(encoding="utf-8") == "// CURRENT V2\n"


@pytest.mark.unit
@pytest.mark.parametrize("bad_member", ["../escape.txt", "/etc/passwd", "C:\\Windows\\evil.txt"])
def test_restore_rejects_traversal_and_absolute_zip_entries(tmp_path: Path, bad_member: str) -> None:
    proj = _make_project(tmp_path / "proj_badpath")
    bk = create_backup(proj, reason="v1")
    (proj / "src" / "main.cpp").write_text("// CURRENT V2\n", encoding="utf-8")

    with zipfile.ZipFile(bk.archive_path, "w") as zf:
        zf.writestr(bad_member, "malicious")
    _sync_archive_hash(proj, bk.backup_id)

    with pytest.raises(PathValidationError):
        restore_backup(proj, bk.backup_id)
    assert (proj / "src" / "main.cpp").read_text(encoding="utf-8") == "// CURRENT V2\n"


@pytest.mark.unit
def test_restore_rejects_zip_with_symlink_entry(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "proj_sym")
    bk = create_backup(proj, reason="v1")
    (proj / "src" / "main.cpp").write_text("// CURRENT V2\n", encoding="utf-8")

    with zipfile.ZipFile(bk.archive_path, "w") as zf:
        zi = zipfile.ZipInfo("src/evil_link")
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, "../../etc/passwd")
    _sync_archive_hash(proj, bk.backup_id)

    with pytest.raises(BackupIntegrityError, match="symlink"):
        restore_backup(proj, bk.backup_id)
    assert (proj / "src" / "main.cpp").read_text(encoding="utf-8") == "// CURRENT V2\n"


@pytest.mark.unit
def test_restore_rejects_zip_with_duplicate_entry(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "proj_dup")
    bk = create_backup(proj, reason="v1")
    (proj / "src" / "main.cpp").write_text("// CURRENT V2\n", encoding="utf-8")

    with zipfile.ZipFile(bk.archive_path, "w") as zf:
        zf.writestr("src/main.cpp", "first")
        zf.writestr("src/main.cpp", "second")
    _sync_archive_hash(proj, bk.backup_id)

    with pytest.raises(BackupIntegrityError, match="Duplicate"):
        restore_backup(proj, bk.backup_id)
    assert (proj / "src" / "main.cpp").read_text(encoding="utf-8") == "// CURRENT V2\n"


@pytest.mark.unit
def test_restore_rejects_tampered_archive_hash_mismatch(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "proj_hash")
    bk = create_backup(proj, reason="v1")
    (proj / "src" / "main.cpp").write_text("// CURRENT V2\n", encoding="utf-8")

    # Tamper archive without updating metadata hash
    with zipfile.ZipFile(bk.archive_path, "w") as zf:
        zf.writestr("src/main.cpp", "// TAMPERED\n")

    with pytest.raises(BackupIntegrityError, match="SHA-256 mismatch"):
        restore_backup(proj, bk.backup_id)
    assert (proj / "src" / "main.cpp").read_text(encoding="utf-8") == "// CURRENT V2\n"


@pytest.mark.integration
def test_failure_during_staging_extraction_leaves_project_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _make_project(tmp_path / "proj_extract_fail")
    bk = create_backup(proj, reason="v1")
    (proj / "src" / "main.cpp").write_text("// CURRENT V2\n", encoding="utf-8")

    def boom(*args, **kwargs):
        raise BackupIntegrityError("Simulated extraction disk failure")

    monkeypatch.setattr(backup_mod, "_extract_to_staging", boom)

    with pytest.raises(BackupIntegrityError, match="Simulated extraction"):
        restore_backup(proj, bk.backup_id)
    assert (proj / "src" / "main.cpp").read_text(encoding="utf-8") == "// CURRENT V2\n"
    assert not (proj / ".eufi" / "staging").exists()


@pytest.mark.integration
def test_failure_during_commit_rolls_back_to_pre_restore_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _make_project(tmp_path / "proj_commit_fail")
    bk = create_backup(proj, reason="v1")
    (proj / "src" / "main.cpp").write_text("// CURRENT V2\n", encoding="utf-8")

    real_apply = backup_mod._apply_staging_to_project
    calls = {"count": 0}

    def fail_first_apply(staging_dir: Path, root: Path, staged_files: list[str]) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            # Partially corrupt project before failing so rollback must actually restore it
            (root / "src" / "main.cpp").write_text("// PARTIAL CORRUPT\n", encoding="utf-8")
            raise OSError("Simulated write error mid-commit")
        real_apply(staging_dir, root, staged_files)

    monkeypatch.setattr(backup_mod, "_apply_staging_to_project", fail_first_apply)

    with pytest.raises(BackupIntegrityError) as exc_info:
        restore_backup(proj, bk.backup_id)
    assert exc_info.value.recovery_snapshot_id != ""
    # Project must be rolled back to V2 cleanly!
    assert (proj / "src" / "main.cpp").read_text(encoding="utf-8") == "// CURRENT V2\n"


@pytest.mark.integration
def test_failure_during_commit_and_rollback_preserves_recoverable_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _make_project(tmp_path / "proj_double_fail")
    bk = create_backup(proj, reason="v1")
    (proj / "src" / "main.cpp").write_text("// CURRENT V2\n", encoding="utf-8")

    def always_fail(staging_dir: Path, root: Path, staged_files: list[str]) -> None:
        raise OSError("Simulated persistent disk failure")

    monkeypatch.setattr(backup_mod, "_apply_staging_to_project", always_fail)

    with pytest.raises(BackupIntegrityError) as exc_info:
        restore_backup(proj, bk.backup_id)

    err = exc_info.value
    assert err.recovery_snapshot_id != ""
    assert Path(err.recovery_archive_path).is_file()
    # Original V2 snapshot is preserved and recoverable once disk recovers
    monkeypatch.undo()
    restore_backup(proj, err.recovery_snapshot_id)
    assert (proj / "src" / "main.cpp").read_text(encoding="utf-8") == "// CURRENT V2\n"
