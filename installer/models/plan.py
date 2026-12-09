"""Installation preview, change plan, and conflict models."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class PlannedFileAction:
    """A single file creation, modification, deletion, or skip planned by the engine."""

    path: str  # Relative to project root
    action: str  # "create", "update", "skip", "delete", "conflict", "patch"
    module_id: str
    reason: str
    diff_preview: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ConflictItem:
    """Explicitly surfaced conflict preventing silent overwrite of user files."""

    path: str
    module_id: str
    reason: str
    resolution_hint: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class InstallPlan:
    """Dry-run execution plan shown to the user before modifying any file."""

    project_root: str
    selected_modules: list[str]
    resolved_modules: list[str]
    auto_added_dependencies: list[str]
    options: dict[str, dict[str, Any]] = field(default_factory=dict)
    file_actions: list[PlannedFileAction] = field(default_factory=list)
    conflicts: list[ConflictItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    pio_lib_deps_to_add: list[str] = field(default_factory=list)
    build_flags_to_add: list[str] = field(default_factory=list)
    can_proceed: bool = True
    plan_fingerprint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_root": self.project_root,
            "selected_modules": self.selected_modules,
            "resolved_modules": self.resolved_modules,
            "auto_added_dependencies": self.auto_added_dependencies,
            "options": self.options,
            "file_actions": [a.to_dict() for a in self.file_actions],
            "conflicts": [c.to_dict() for c in self.conflicts],
            "warnings": self.warnings,
            "pio_lib_deps_to_add": self.pio_lib_deps_to_add,
            "build_flags_to_add": self.build_flags_to_add,
            "can_proceed": self.can_proceed,
            "plan_fingerprint": self.plan_fingerprint,
            "summary": {
                "create": sum(1 for a in self.file_actions if a.action == "create"),
                "update": sum(1 for a in self.file_actions if a.action == "update"),
                "patch": sum(1 for a in self.file_actions if a.action == "patch"),
                "skip": sum(1 for a in self.file_actions if a.action == "skip"),
                "delete": sum(1 for a in self.file_actions if a.action == "delete"),
                "conflicts": len(self.conflicts),
            },
        }
