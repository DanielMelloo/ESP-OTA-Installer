"""Per-operation structured, secret-redacted logging in <project>/.eufi/logs/ (Phase 3A)."""

from __future__ import annotations

import json
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from installer import __version__ as INSTALLER_VERSION
from installer.core.atomic_io import atomic_write_text
from installer.core.paths import resolve_inside
from installer.core.security_audit import redact_data, redact_text
from installer.models.errors import EufiError, new_diagnostic_id, new_operation_id


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _logs_dir(project_root: Path) -> Path:
    return project_root / ".eufi" / "logs"


class OperationLogger:
    """Collects stage events and structured errors for one operation and writes a redacted log file."""

    def __init__(
        self,
        project_root: Path | str,
        operation: str,
        *,
        operation_id: str | None = None,
        diagnostic_id: str | None = None,
    ) -> None:
        self.project_root = Path(project_root).resolve()
        self.operation = operation
        self.operation_id = operation_id or new_operation_id(operation)
        self.diagnostic_id = diagnostic_id or new_diagnostic_id()
        self.started_at = _utc_now()
        self.finished_at = ""
        self.stages: list[dict[str, Any]] = []
        self.errors: list[dict[str, Any]] = []
        self.warnings: list[str] = []
        self.metadata: dict[str, Any] = {}

    def record_stage(
        self,
        stage: str,
        status: str,
        message: str = "",
        *,
        affected_path: str = "",
    ) -> None:
        self.stages.append(
            {
                "timestamp": _utc_now(),
                "stage": stage,
                "status": status,
                "message": redact_text(message),
                "affected_path": affected_path,
            }
        )

    def record_warning(self, message: str) -> None:
        self.warnings.append(redact_text(message))

    def record_error(self, error: EufiError) -> None:
        if not error.operation_id:
            error.operation_id = self.operation_id
        self.errors.append(error.to_dict())

    def set_metadata(self, **kwargs: Any) -> None:
        self.metadata.update(redact_data(kwargs))

    def flush(self, *, success: bool, backup_id: str = "", mutated_project: bool = False) -> str:
        """Atomically persist the redacted JSON log under <project>/.eufi/logs/<operation_id>.json.

        Returns the relative path (posix) on success, or "" if the project directory does not exist.
        """
        if not self.project_root.is_dir():
            return ""

        self.finished_at = _utc_now()
        rel_path = f".eufi/logs/{self.operation_id}.json"
        try:
            target = resolve_inside(self.project_root, rel_path)
            payload = redact_data(
                {
                    "operation_id": self.operation_id,
                    "diagnostic_id": self.diagnostic_id,
                    "operation": self.operation,
                    "success": success,
                    "mutated_project": mutated_project,
                    "backup_id": backup_id,
                    "started_at": self.started_at,
                    "finished_at": self.finished_at,
                    "environment": {
                        "installer_version": INSTALLER_VERSION,
                        "python_version": sys.version.split()[0],
                        "platform": platform.platform(),
                    },
                    "metadata": self.metadata,
                    "stages": self.stages,
                    "warnings": self.warnings,
                    "errors": self.errors,
                }
            )
            atomic_write_text(
                target,
                json.dumps(payload, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            prune_old_logs(self.project_root, keep_latest=30)
            return rel_path
        except OSError:
            return ""


def list_operation_logs(project_root: Path | str) -> list[dict[str, Any]]:
    """Return metadata summaries of persisted operation logs, newest first."""
    root = Path(project_root).resolve()
    ldir = _logs_dir(root)
    if not ldir.is_dir():
        return []
    records: list[dict[str, Any]] = []
    for path in sorted(ldir.glob("*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                records.append(
                    {
                        "operation_id": data.get("operation_id", path.stem),
                        "diagnostic_id": data.get("diagnostic_id", ""),
                        "operation": data.get("operation", ""),
                        "success": bool(data.get("success", False)),
                        "started_at": data.get("started_at", ""),
                        "finished_at": data.get("finished_at", ""),
                        "error_count": len(data.get("errors", [])),
                        "rel_path": f".eufi/logs/{path.name}",
                    }
                )
        except (OSError, json.JSONDecodeError):
            continue
    return records


def read_operation_log(project_root: Path | str, operation_id: str) -> dict[str, Any]:
    """Read a specific persisted operation log safely confined inside .eufi/logs/."""
    root = Path(project_root).resolve()
    safe_name = f"{operation_id}.json" if not operation_id.endswith(".json") else operation_id
    target = resolve_inside(root, f".eufi/logs/{safe_name}")
    if not target.is_file():
        raise FileNotFoundError(f"Operation log not found: {operation_id}")
    return json.loads(target.read_text(encoding="utf-8"))


def prune_old_logs(project_root: Path | str, *, keep_latest: int = 30) -> int:
    """Keep only the newest `keep_latest` log files in <project>/.eufi/logs/."""
    root = Path(project_root).resolve()
    ldir = _logs_dir(root)
    if not ldir.is_dir():
        return 0
    files = sorted(ldir.glob("*.json"), reverse=True)
    removed = 0
    for stale in files[max(0, int(keep_latest)) :]:
        try:
            stale.unlink(missing_ok=True)
            removed += 1
        except OSError:
            pass
    return removed
