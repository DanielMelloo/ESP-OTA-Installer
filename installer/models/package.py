"""Versioned firmware module package models."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class CompatibilitySpec:
    platforms: list[str] = field(default_factory=list)
    frameworks: list[str] = field(default_factory=list)
    boards: list[str] = field(default_factory=list)
    min_flash_mb: int = 4
    notes: str = ""


@dataclass
class DependencySpec:
    modules: list[str] = field(default_factory=list)
    pio_lib_deps: list[str] = field(default_factory=list)
    build_flags: list[str] = field(default_factory=list)


@dataclass
class FileSpec:
    source: str
    target: str
    kind: str = "code"  # "code", "web_asset", "doc"


@dataclass
class WebSpec:
    has_ui: bool = False
    section_id: str = ""
    section_title: str = ""
    api_endpoints: list[str] = field(default_factory=list)


@dataclass
class ModuleOption:
    key: str
    label: str
    option_type: str  # "choice", "int", "bool", "string"
    default: Any
    description: str = ""
    choices: list[str] = field(default_factory=list)
    min_value: int | None = None
    max_value: int | None = None


@dataclass
class ModuleManifest:
    """Declarative manifest for an installable firmware module package."""

    id: str
    name: str
    version: str
    description: str
    category: str
    trust_level: str = "official"  # "official" | "third-party"
    author: str = "EUFI Project"
    required: bool = False
    compatibility: CompatibilitySpec = field(default_factory=CompatibilitySpec)
    dependencies: DependencySpec = field(default_factory=DependencySpec)
    files: list[FileSpec] = field(default_factory=list)
    web: WebSpec = field(default_factory=WebSpec)
    options: list[ModuleOption] = field(default_factory=list)
    cpp_header: str = ""
    cpp_class: str = ""
    cpp_instance: str = ""
    cpp_define: str = ""
    package_dir: str = ""
    checksums: dict[str, str] = field(default_factory=dict)
    verified: bool = True
    verification_warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
