"""State persistence, backup records, and operation report models."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class InstalledModuleRecord:
    module_id: str
    version: str
    installed_at: str
    options: dict[str, Any] = field(default_factory=dict)
    managed_files: dict[str, str] = field(default_factory=dict)  # rel_path -> sha256


@dataclass
class ProjectState:
    """Persisted in <project>/.eufi/state.json to track managed files & versions."""

    schema_version: int = 1
    installer_version: str = "1.0.0"
    selected_env: str = ""
    updated_at: str = ""
    modules: dict[str, InstalledModuleRecord] = field(default_factory=dict)
    generated_files: dict[str, str] = field(default_factory=dict)  # rel_path -> sha256

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "installer_version": self.installer_version,
            "selected_env": self.selected_env,
            "updated_at": self.updated_at,
            "modules": {k: asdict(v) for k, v in self.modules.items()},
            "generated_files": dict(self.generated_files),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProjectState":
        modules: dict[str, InstalledModuleRecord] = {}
        for mid, mdata in data.get("modules", {}).items():
            modules[mid] = InstalledModuleRecord(
                module_id=mdata.get("module_id", mid),
                version=mdata.get("version", "0.0.0"),
                installed_at=mdata.get("installed_at", ""),
                options=dict(mdata.get("options", {})),
                managed_files=dict(mdata.get("managed_files", {})),
            )
        return cls(
            schema_version=int(data.get("schema_version", 1)),
            installer_version=str(data.get("installer_version", "1.0.0")),
            selected_env=str(data.get("selected_env", "")),
            updated_at=str(data.get("updated_at", "")),
            modules=modules,
            generated_files=dict(data.get("generated_files", {})),
        )


@dataclass
class BackupRecord:
    """Metadata describing a backup snapshot of a project."""

    backup_id: str
    created_at: str
    reason: str
    archive_path: str
    file_count: int
    size_bytes: int
    archive_sha256: str = ""
    file_hashes: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class OperationReport:
    """Structured final report for install, uninstall, or restore operations."""

    operation: str  # "install", "uninstall", "restore"
    success: bool
    started_at: str
    finished_at: str
    project_root: str
    backup_id: str = ""
    modules_affected: list[str] = field(default_factory=list)
    created_files: list[str] = field(default_factory=list)
    updated_files: list[str] = field(default_factory=list)
    patched_files: list[str] = field(default_factory=list)
    removed_files: list[str] = field(default_factory=list)
    skipped_files: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    build_test: dict[str, Any] | None = None
    rolled_back: bool = False
    integration_snippet: str = ""
    operation_id: str = ""
    diagnostic_id: str = ""
    operation_stage: str = ""
    mutated_project: bool = False
    install_status: str = ""  # "succeeded" | "failed" | "rolled_back" | "blocked"
    build_status: str = "not_run"  # "not_run" | "succeeded" | "failed" | "cancelled" | "skipped"
    structured_errors: list[dict[str, Any]] = field(default_factory=list)
    log_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
