"""Project detection and diagnostics data models."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class EnvironmentInfo:
    """Represents a build environment (e.g., [env:esp32dev] in platformio.ini)."""

    name: str
    platform: str = ""
    board: str = ""
    framework: list[str] = field(default_factory=list)
    lib_deps: list[str] = field(default_factory=list)
    build_flags: list[str] = field(default_factory=list)
    board_build_partitions: str = ""
    board_build_filesystem: str = ""
    monitor_speed: str = ""
    upload_protocol: str = ""
    raw_options: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ProjectInfo:
    """Detected structure and metadata of an embedded project directory."""

    root_path: str
    name: str
    project_type: str  # "platformio", "arduino", "unknown"
    config_file: str = ""
    environments: list[EnvironmentInfo] = field(default_factory=list)
    selected_env: str = ""
    detected_board: str = ""
    detected_platform: str = ""
    detected_framework: str = ""
    board_family: str = ""  # e.g., "esp32", "esp32s3", "esp32c3", "unknown"
    board_detection_source: str = ""  # "board_id_registry" | "name_heuristic" | "unresolved"
    board_detection_confidence: str = ""  # "high" | "low" | "none"
    config_resolution: str = "complete"  # "complete" | "pio_cli" | "partial"
    config_warnings: list[str] = field(default_factory=list)
    detected_flash_mb: int | None = None
    detected_app_partition_kb: int | None = None
    src_dir: str = "src"
    lib_dir: str = "lib"
    data_dir: str = "data"
    has_main_source: bool = False
    main_source_path: str = ""
    has_existing_eufi: bool = False
    installed_modules: list[str] = field(default_factory=list)
    source_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DiagnosticItem:
    """Single diagnostic finding from compatibility or project analysis."""

    code: str
    severity: str  # "error", "warning", "info", "ok"
    category: str  # "structure", "compatibility", "ota", "network", "security", "toolchain", "conflict"
    title: str
    message: str
    recommendation: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DiagnosticReport:
    """Full compatibility and health diagnostic for a project."""

    project: ProjectInfo
    compatible: bool
    items: list[DiagnosticItem] = field(default_factory=list)
    capabilities: dict[str, Any] = field(default_factory=dict)

    @property
    def errors(self) -> list[DiagnosticItem]:
        return [i for i in self.items if i.severity == "error"]

    @property
    def warnings(self) -> list[DiagnosticItem]:
        return [i for i in self.items if i.severity == "warning"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "project": self.project.to_dict(),
            "compatible": self.compatible,
            "items": [i.to_dict() for i in self.items],
            "capabilities": self.capabilities,
            "summary": {
                "errors": len(self.errors),
                "warnings": len(self.warnings),
                "total": len(self.items),
            },
        }
