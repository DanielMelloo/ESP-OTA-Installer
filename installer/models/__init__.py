"""Data models for ESP Universal Framework Installer."""

from installer.models.package import (
    COMPAT_COMPATIBLE,
    COMPAT_INCOMPATIBLE,
    COMPAT_UNKNOWN,
    CompatibilitySpec,
    DependencySpec,
    FileSpec,
    ModuleCompatibility,
    ModuleManifest,
    ModuleOption,
    WebSpec,
)
from installer.models.plan import ConflictItem, InstallPlan, PlannedFileAction
from installer.models.project import (
    DiagnosticItem,
    DiagnosticReport,
    EnvironmentInfo,
    ProjectInfo,
)
from installer.models.state import (
    BackupRecord,
    InstalledModuleRecord,
    OperationReport,
    ProjectState,
)

__all__ = [
    "BackupRecord",
    "CompatibilitySpec",
    "ConflictItem",
    "DependencySpec",
    "DiagnosticItem",
    "DiagnosticReport",
    "EnvironmentInfo",
    "FileSpec",
    "InstallPlan",
    "InstalledModuleRecord",
    "ModuleManifest",
    "ModuleOption",
    "OperationReport",
    "PlannedFileAction",
    "ProjectInfo",
    "ProjectState",
    "WebSpec",
]
