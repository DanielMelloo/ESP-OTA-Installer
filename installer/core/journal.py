"""Transactional per-operation journal in <project>/.eufi/operations/ (Phase 4A)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from installer.core.atomic_io import atomic_write_text
from installer.core.paths import resolve_inside
from installer.core.security_audit import redact_data, redact_text


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ops_dir(project_root: Path) -> Path:
    return project_root / ".eufi" / "operations"


@dataclass
class OperationJournalRecord:
    """Persistent state of a mutating operation for crash/interruption detection."""

    operation_id: str
    operation: str  # "install" | "uninstall" | "restore"
    status: str  # "in_progress" | "completed" | "failed" | "rolled_back" | "abandoned"
    stage: str
    started_at: str
    updated_at: str
    finished_at: str = ""
    backup_id: str = ""
    mutated_project: bool = False
    install_status: str = "pending"  # "pending" | "succeeded" | "failed" | "rolled_back"
    build_status: str = "not_run"  # "not_run" | "succeeded" | "failed" | "cancelled" | "skipped"
    modules: list[str] = field(default_factory=list)
    error_summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return redact_data(asdict(self))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OperationJournalRecord":
        return cls(
            operation_id=str(data.get("operation_id", "")),
            operation=str(data.get("operation", "")),
            status=str(data.get("status", "in_progress")),
            stage=str(data.get("stage", "")),
            started_at=str(data.get("started_at", "")),
            updated_at=str(data.get("updated_at", "")),
            finished_at=str(data.get("finished_at", "")),
            backup_id=str(data.get("backup_id", "")),
            mutated_project=bool(data.get("mutated_project", False)),
            install_status=str(data.get("install_status", "pending")),
            build_status=str(data.get("build_status", "not_run")),
            modules=list(data.get("modules", [])),
            error_summary=str(data.get("error_summary", "")),
        )


class OperationJournal:
    """Writes atomic stage checkpoints for an active operation."""

    def __init__(
        self,
        project_root: Path | str,
        operation_id: str,
        operation: str,
        *,
        modules: list[str] | None = None,
    ) -> None:
        self.project_root = Path(project_root).resolve()
        now = _utc_now()
        self.record = OperationJournalRecord(
            operation_id=operation_id,
            operation=operation,
            status="in_progress",
            stage="init",
            started_at=now,
            updated_at=now,
            modules=list(modules or []),
        )
        self._rel_path = f".eufi/operations/{operation_id}.json"

    def _persist(self) -> None:
        if not self.project_root.is_dir():
            return
        target = resolve_inside(self.project_root, self._rel_path)
        self.record.updated_at = _utc_now()
        atomic_write_text(
            target,
            json.dumps(self.record.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def start(self, stage: str = "backup") -> None:
        self.record.stage = stage
        self._persist()

    def advance(
        self,
        stage: str,
        *,
        backup_id: str | None = None,
        mutated_project: bool | None = None,
        install_status: str | None = None,
        build_status: str | None = None,
    ) -> None:
        self.record.stage = stage
        if backup_id is not None:
            self.record.backup_id = backup_id
        if mutated_project is not None:
            self.record.mutated_project = mutated_project
        if install_status is not None:
            self.record.install_status = install_status
        if build_status is not None:
            self.record.build_status = build_status
        self._persist()

    def finish(
        self,
        status: str,
        *,
        stage: str | None = None,
        install_status: str | None = None,
        build_status: str | None = None,
        error_summary: str = "",
    ) -> None:
        self.record.status = status
        if stage is not None:
            self.record.stage = stage
        if install_status is not None:
            self.record.install_status = install_status
        if build_status is not None:
            self.record.build_status = build_status
        if error_summary:
            self.record.error_summary = redact_text(error_summary)
        self.record.finished_at = _utc_now()
        self._persist()
        prune_old_operations(self.project_root, keep_latest=20)


def list_operations(project_root: Path | str) -> list[OperationJournalRecord]:
    """Return all journaled operations in <project>/.eufi/operations/, newest first."""
    root = Path(project_root).resolve()
    odir = _ops_dir(root)
    if not odir.is_dir():
        return []
    records: list[OperationJournalRecord] = []
    for path in sorted(odir.glob("*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                records.append(OperationJournalRecord.from_dict(data))
        except (OSError, json.JSONDecodeError):
            continue
    return records


def find_incomplete_operations(project_root: Path | str) -> list[OperationJournalRecord]:
    """Return any operations left in 'in_progress' state (interrupted/crashed mid-run)."""
    return [op for op in list_operations(project_root) if op.status == "in_progress"]


def mark_operation_resolved(
    project_root: Path | str,
    operation_id: str,
    *,
    resolution: str = "abandoned",
) -> OperationJournalRecord:
    """Mark an interrupted operation journal entry as resolved/abandoned safely."""
    root = Path(project_root).resolve()
    safe_name = f"{operation_id}.json" if not operation_id.endswith(".json") else operation_id
    target = resolve_inside(root, f".eufi/operations/{safe_name}")
    if not target.is_file():
        raise FileNotFoundError(f"Operation journal not found: {operation_id}")
    rec = OperationJournalRecord.from_dict(json.loads(target.read_text(encoding="utf-8")))
    rec.status = resolution
    rec.updated_at = _utc_now()
    rec.finished_at = rec.updated_at
    atomic_write_text(
        target,
        json.dumps(rec.to_dict(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return rec


def prune_old_operations(project_root: Path | str, *, keep_latest: int = 20) -> int:
    """Remove oldest finished operation journals beyond `keep_latest`. Never removes 'in_progress'."""
    root = Path(project_root).resolve()
    odir = _ops_dir(root)
    if not odir.is_dir():
        return 0
    finished_files: list[Path] = []
    for path in sorted(odir.glob("*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("status") != "in_progress":
                finished_files.append(path)
        except (OSError, json.JSONDecodeError):
            continue
    removed = 0
    for stale in finished_files[max(0, int(keep_latest)) :]:
        try:
            stale.unlink(missing_ok=True)
            removed += 1
        except OSError:
            pass
    return removed
