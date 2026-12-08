"""Project backup and restore manager (.eufi/backups)."""

from __future__ import annotations

import json
import os
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from installer.core.paths import PathValidationError, resolve_inside
from installer.models.state import BackupRecord

EXCLUDED_DIRS = {".git", ".pio", ".vscode", "__pycache__", "node_modules"}


def _backups_dir(project_root: Path) -> Path:
    return project_root / ".eufi" / "backups"


def _is_excluded(rel_path: Path) -> bool:
    parts = rel_path.parts
    if not parts:
        return True
    if parts[0] in EXCLUDED_DIRS:
        return True
    if len(parts) >= 2 and parts[0] == ".eufi" and parts[1] == "backups":
        return True
    return False


def create_backup(project_root: str | Path, reason: str = "pre-install") -> BackupRecord:
    """Create a timestamped ZIP backup of the project before modifying any files."""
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
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(root):
            cur = Path(dirpath)
            rel_dir = cur.relative_to(root)
            # Prune excluded subdirectories in-place
            dirnames[:] = [
                d
                for d in sorted(dirnames)
                if not _is_excluded(rel_dir / d)
            ]
            for fname in sorted(filenames):
                fpath = cur / fname
                rel = fpath.relative_to(root)
                if _is_excluded(rel):
                    continue
                zf.write(fpath, arcname=rel.as_posix())
                file_count += 1

    record = BackupRecord(
        backup_id=backup_id,
        created_at=now.isoformat(),
        reason=reason,
        archive_path=str(archive_path),
        file_count=file_count,
        size_bytes=archive_path.stat().st_size,
    )
    meta_path.write_text(json.dumps(record.to_dict(), indent=2), encoding="utf-8")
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
                # Fallback to relative resolution inside backups dir
                alt = bdir / f"{data['backup_id']}.zip"
                if alt.is_file():
                    data["archive_path"] = str(alt)
                else:
                    continue
            records.append(BackupRecord(**data))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return records


def restore_backup(project_root: str | Path, backup_id: str) -> BackupRecord:
    """Restore project files from a previous backup snapshot.

    Preserves .eufi/backups, .git, and .pio directories while rolling back
    all tracked project files to the exact snapshot state.
    """
    root = Path(project_root).expanduser().resolve()
    records = {r.backup_id: r for r in list_backups(root)}
    if backup_id not in records:
        raise FileNotFoundError(f"Backup '{backup_id}' not found in {root}")

    record = records[backup_id]
    archive = Path(record.archive_path)
    if not archive.is_file():
        raise FileNotFoundError(f"Backup archive missing: {archive}")

    # Validate archive paths strictly with resolve_inside() to prevent Zip Slip / traversal
    with zipfile.ZipFile(archive, "r") as zf:
        for info in zf.infolist():
            member = info.filename
            if member.endswith("/") or member.endswith("\\"):
                # Validate directory entry path without trailing slash
                stripped = member.rstrip("/\\")
                if stripped:
                    resolve_inside(root, stripped)
                continue
            resolve_inside(root, member)

    # Remove non-excluded files currently in project root so files created after backup are cleaned up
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
            fpath.unlink(missing_ok=True)
        for dname in dirnames:
            dpath = cur / dname
            rel = dpath.relative_to(root)
            if _is_excluded(rel):
                continue
            try:
                if dpath.is_dir() and not any(dpath.iterdir()):
                    shutil.rmtree(dpath, ignore_errors=True)
            except OSError:
                pass

    # Extract backup snapshot back into project root
    with zipfile.ZipFile(archive, "r") as zf:
        zf.extractall(root)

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
