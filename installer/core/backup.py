"""Project backup and restore manager (.eufi/backups) with ZIP validation, staging, and rollback."""

from __future__ import annotations

import json
import os
import shutil
import stat
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from installer.core.atomic_io import atomic_write_bytes, atomic_write_text
from installer.core.paths import PathValidationError, resolve_inside, validate_relative_path
from installer.core.security_audit import sha256_file
from installer.models.state import BackupRecord

EXCLUDED_DIRS = {".git", ".pio", ".vscode", "__pycache__", "node_modules"}


class BackupIntegrityError(ValueError):
    """Raised when a backup archive fails validation, extraction, or restore."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "RESTORE_FAILED",
        recovery_snapshot_id: str = "",
        recovery_archive_path: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.recovery_snapshot_id = recovery_snapshot_id
        self.recovery_archive_path = recovery_archive_path


def _backups_dir(project_root: Path) -> Path:
    return project_root / ".eufi" / "backups"


def _staging_root(project_root: Path) -> Path:
    return project_root / ".eufi" / "staging"


def _is_excluded(rel_path: Path) -> bool:
    parts = rel_path.parts
    if not parts:
        return True
    if parts[0] in EXCLUDED_DIRS:
        return True
    if len(parts) >= 2 and parts[0] == ".eufi" and parts[1] in {"backups", "staging"}:
        return True
    return False


def _is_zip_symlink_or_special(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    if mode == 0:
        return False
    return bool(
        stat.S_ISLNK(mode)
        or stat.S_ISFIFO(mode)
        or stat.S_ISCHR(mode)
        or stat.S_ISBLK(mode)
        or stat.S_ISSOCK(mode)
    )


def create_backup(project_root: str | Path, reason: str = "pre-install") -> BackupRecord:
    """Create a timestamped ZIP backup with per-file and archive SHA-256 integrity hashes."""
    root = Path(project_root).expanduser().resolve()
    bdir = _backups_dir(root)
    bdir.mkdir(parents=True, exist_ok=True)

    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%S_%fZ")
    safe_reason = "".join(c if c.isalnum() or c in "-_" else "_" for c in reason)[:32]
    backup_id = f"{stamp}_{safe_reason}"
    archive_path = bdir / f"{backup_id}.zip"
    meta_path = bdir / f"{backup_id}.json"

    file_count = 0
    file_hashes: dict[str, str] = {}
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(root):
            cur = Path(dirpath)
            rel_dir = cur.relative_to(root)
            dirnames[:] = [
                d
                for d in sorted(dirnames)
                if not _is_excluded(rel_dir / d) and not (cur / d).is_symlink()
            ]
            for fname in sorted(filenames):
                fpath = cur / fname
                if fpath.is_symlink():
                    continue
                rel = fpath.relative_to(root)
                if _is_excluded(rel):
                    continue
                arcname = rel.as_posix()
                zf.write(fpath, arcname=arcname)
                file_hashes[arcname] = sha256_file(fpath)
                file_count += 1

    record = BackupRecord(
        backup_id=backup_id,
        created_at=now.isoformat(),
        reason=reason,
        archive_path=str(archive_path),
        file_count=file_count,
        size_bytes=archive_path.stat().st_size,
        archive_sha256=sha256_file(archive_path),
        file_hashes=file_hashes,
    )
    atomic_write_text(meta_path, json.dumps(record.to_dict(), indent=2), encoding="utf-8")
    return record


def list_backups(project_root: str | Path) -> list[BackupRecord]:
    """List available backups for a project, newest first."""
    root = Path(project_root).expanduser().resolve()
    bdir = _backups_dir(root)
    if not bdir.is_dir():
        return []

    records: list[BackupRecord] = []
    for meta_file in sorted(bdir.glob("*.json"), reverse=True):
        try:
            data = json.loads(meta_file.read_text(encoding="utf-8"))
            archive = Path(data["archive_path"])
            if not archive.is_file():
                alt = bdir / f"{data['backup_id']}.zip"
                if alt.is_file():
                    data["archive_path"] = str(alt)
                else:
                    continue
            records.append(
                BackupRecord(
                    backup_id=str(data["backup_id"]),
                    created_at=str(data["created_at"]),
                    reason=str(data["reason"]),
                    archive_path=str(data["archive_path"]),
                    file_count=int(data["file_count"]),
                    size_bytes=int(data["size_bytes"]),
                    archive_sha256=str(data.get("archive_sha256", "")),
                    file_hashes=dict(data.get("file_hashes", {})),
                )
            )
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return records


def validate_backup_archive(
    archive_path: str | Path,
    project_root: str | Path,
    record: BackupRecord | None = None,
) -> list[str]:
    """Validate ZIP integrity, paths, symlinks, duplicates, and optional archive hash.

    Returns the list of validated relative POSIX file paths contained in the archive.
    Raises PathValidationError or BackupIntegrityError on any unsafe or corrupted archive.
    """
    archive = Path(archive_path)
    root = Path(project_root).expanduser().resolve()
    if not archive.is_file():
        raise FileNotFoundError(f"Backup archive missing: {archive}")

    if record and record.archive_sha256:
        actual_archive_hash = sha256_file(archive)
        if actual_archive_hash != record.archive_sha256:
            raise BackupIntegrityError(
                f"Backup archive SHA-256 mismatch for '{record.backup_id}' "
                f"(expected {record.archive_sha256[:12]}..., got {actual_archive_hash[:12]}...)."
            )

    file_entries: list[str] = []
    seen_files: set[str] = set()

    try:
        with zipfile.ZipFile(archive, "r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                raise BackupIntegrityError(
                    f"Corrupted or truncated entry in backup archive: '{bad_member}'."
                )

            for info in zf.infolist():
                member = info.filename
                if _is_zip_symlink_or_special(info):
                    raise BackupIntegrityError(
                        f"Unsupported symlink or special file entry in backup archive: '{member}'."
                    )

                is_dir = member.endswith("/") or member.endswith("\\")
                if is_dir:
                    stripped = member.rstrip("/\\")
                    if stripped:
                        parts = validate_relative_path(stripped)
                        resolve_inside(root, stripped)
                        if _is_excluded(Path(*parts)):
                            raise BackupIntegrityError(
                                f"Backup archive contains unexpected excluded directory: '{member}'."
                            )
                    continue

                parts = validate_relative_path(member)
                resolve_inside(root, member)
                rel_posix = "/".join(parts)
                if _is_excluded(Path(*parts)):
                    raise BackupIntegrityError(
                        f"Backup archive contains unexpected excluded path: '{member}'."
                    )

                dedup_key = rel_posix.lower() if os.name == "nt" else rel_posix
                if dedup_key in seen_files:
                    raise BackupIntegrityError(
                        f"Duplicate file entry in backup archive: '{member}'."
                    )
                seen_files.add(dedup_key)
                file_entries.append(rel_posix)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError) as exc:
        raise BackupIntegrityError(f"Invalid or truncated backup archive: {exc}") from exc

    if record and record.file_hashes:
        missing = sorted(set(record.file_hashes.keys()) - set(file_entries))
        if missing:
            raise BackupIntegrityError(
                f"Backup archive is missing expected file(s) from manifest: {', '.join(missing[:5])}."
            )

    return file_entries


def _extract_to_staging(
    archive: Path,
    staging_dir: Path,
    record: BackupRecord | None = None,
) -> list[str]:
    """Extract validated ZIP file members into a clean staging directory and verify file hashes."""
    staging_dir.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []
    try:
        with zipfile.ZipFile(archive, "r") as zf:
            for info in zf.infolist():
                member = info.filename
                if member.endswith("/") or member.endswith("\\"):
                    continue
                parts = validate_relative_path(member)
                rel_posix = "/".join(parts)
                dst = resolve_inside(staging_dir, rel_posix)
                dst.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src_fh, dst.open("wb") as dst_fh:
                    shutil.copyfileobj(src_fh, dst_fh)
                extracted.append(rel_posix)
    except (zipfile.BadZipFile, OSError, PathValidationError) as exc:
        raise BackupIntegrityError(f"Failed while extracting backup into staging: {exc}") from exc

    if record and record.file_hashes:
        for rel_posix, expected_hash in record.file_hashes.items():
            staged_file = resolve_inside(staging_dir, rel_posix)
            if not staged_file.is_file():
                raise BackupIntegrityError(
                    f"Expected file missing after staging extraction: '{rel_posix}'."
                )
            actual = sha256_file(staged_file)
            if actual != expected_hash:
                raise BackupIntegrityError(
                    f"File integrity mismatch in backup for '{rel_posix}' "
                    f"(expected {expected_hash[:12]}..., got {actual[:12]}...)."
                )

    return extracted


def _apply_staging_to_project(staging_dir: Path, root: Path, staged_files: list[str]) -> None:
    """Commit validated staged files into `root` and prune obsolete non-excluded files."""
    staged_set = {p.lower() if os.name == "nt" else p for p in staged_files}

    # 1. Atomically replace every staged file into project root first
    for rel_posix in staged_files:
        src = resolve_inside(staging_dir, rel_posix)
        dst = resolve_inside(root, rel_posix)
        atomic_write_bytes(dst, src.read_bytes())

    # 2. Remove non-excluded files in project root that do not exist in the restored snapshot
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        cur = Path(dirpath)
        rel_dir = cur.relative_to(root)
        if rel_dir != Path(".") and _is_excluded(rel_dir):
            continue
        for fname in filenames:
            fpath = cur / fname
            rel = fpath.relative_to(root)
            if _is_excluded(rel):
                continue
            rel_key = rel.as_posix().lower() if os.name == "nt" else rel.as_posix()
            if rel_key not in staged_set:
                fpath.unlink(missing_ok=True)
        for dname in dirnames:
            dpath = cur / dname
            rel = dpath.relative_to(root)
            if _is_excluded(rel):
                continue
            try:
                if dpath.is_dir() and not any(dpath.iterdir()):
                    dpath.rmdir()
            except OSError:
                pass


def restore_backup(
    project_root: str | Path,
    backup_id: str,
    *,
    create_pre_restore_snapshot: bool = True,
) -> BackupRecord:
    """Safely restore project files from a backup snapshot via staging and pre-restore snapshot.

    1. Validates all ZIP entries, symlinks, duplicates, and hashes before touching the project.
    2. Extracts to a controlled temporary staging folder and verifies per-file hashes.
    3. Captures a pre-restore safety snapshot of the current project state.
    4. Applies staged files to the project; rolls back automatically to the pre-restore snapshot
       if committing fails.
    """
    root = Path(project_root).expanduser().resolve()
    records = {r.backup_id: r for r in list_backups(root)}
    if backup_id not in records:
        raise FileNotFoundError(f"Backup '{backup_id}' not found in {root}")

    record = records[backup_id]
    archive = Path(record.archive_path)
    if not archive.is_file():
        raise FileNotFoundError(f"Backup archive missing: {archive}")

    # Step 1: Full pre-flight validation BEFORE touching project or creating snapshots
    validate_backup_archive(archive, root, record=record)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    staging_dir = _staging_root(root) / f"restore_{stamp}"
    pre_restore_snapshot: BackupRecord | None = None

    try:
        # Step 2: Extract into controlled staging directory and verify hashes
        staged_files = _extract_to_staging(archive, staging_dir, record=record)

        # Step 3: Snapshot current project state before mutating anything
        if create_pre_restore_snapshot:
            pre_restore_snapshot = create_backup(root, reason="pre-restore")

        # Step 4: Commit staged files into project root
        try:
            _apply_staging_to_project(staging_dir, root, staged_files)
        except Exception as apply_exc:  # noqa: BLE001
            if pre_restore_snapshot is not None:
                try:
                    restore_backup(
                        root,
                        pre_restore_snapshot.backup_id,
                        create_pre_restore_snapshot=False,
                    )
                except Exception as rb_exc:  # noqa: BLE001
                    raise BackupIntegrityError(
                        f"Restore failed ({apply_exc}) AND rollback to pre-restore snapshot "
                        f"'{pre_restore_snapshot.backup_id}' also failed ({rb_exc}). "
                        f"Your intact pre-restore snapshot is preserved at: {pre_restore_snapshot.archive_path}",
                        code="RESTORE_FAILED",
                        recovery_snapshot_id=pre_restore_snapshot.backup_id,
                        recovery_archive_path=pre_restore_snapshot.archive_path,
                    ) from apply_exc
                raise BackupIntegrityError(
                    f"Restore failed ({apply_exc}); project was automatically rolled back to "
                    f"pre-restore snapshot '{pre_restore_snapshot.backup_id}'.",
                    code="RESTORE_FAILED",
                    recovery_snapshot_id=pre_restore_snapshot.backup_id,
                    recovery_archive_path=pre_restore_snapshot.archive_path,
                ) from apply_exc
            raise BackupIntegrityError(
                f"Restore commit failed: {apply_exc}",
                code="RESTORE_FAILED",
            ) from apply_exc
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)
        sroot = _staging_root(root)
        try:
            if sroot.is_dir() and not any(sroot.iterdir()):
                sroot.rmdir()
        except OSError:
            pass

    return record


def delete_backup(project_root: str | Path, backup_id: str) -> dict[str, object]:
    """Delete a specific backup snapshot (.zip and .json metadata)."""
    root = Path(project_root).expanduser().resolve()
    bdir = _backups_dir(root)
    records = {r.backup_id: r for r in list_backups(root)}
    if backup_id not in records:
        raise FileNotFoundError(f"Backup '{backup_id}' not found in {root}")

    rec = records[backup_id]
    freed = rec.size_bytes
    Path(rec.archive_path).unlink(missing_ok=True)
    (bdir / f"{backup_id}.zip").unlink(missing_ok=True)
    (bdir / f"{backup_id}.json").unlink(missing_ok=True)
    return {
        "deleted_id": backup_id,
        "freed_bytes": freed,
    }


def prune_backups(project_root: str | Path, keep_latest: int = 3) -> dict[str, object]:
    """Delete obsolete backups, keeping only the `keep_latest` most recent snapshots."""
    keep = max(0, int(keep_latest))
    records = list_backups(project_root)  # already sorted newest-first
    to_remove = records[keep:]
    removed_ids: list[str] = []
    freed_bytes = 0

    root = Path(project_root).expanduser().resolve()
    bdir = _backups_dir(root)
    for rec in to_remove:
        Path(rec.archive_path).unlink(missing_ok=True)
        (bdir / f"{rec.backup_id}.zip").unlink(missing_ok=True)
        (bdir / f"{rec.backup_id}.json").unlink(missing_ok=True)
        removed_ids.append(rec.backup_id)
        freed_bytes += rec.size_bytes

    return {
        "removed_count": len(removed_ids),
        "removed_ids": removed_ids,
        "freed_bytes": freed_bytes,
        "remaining_count": len(records) - len(removed_ids),
    }
