"""Versioned firmware module package discovery, validation, and dependency resolution."""

from __future__ import annotations

import fnmatch
import json
from pathlib import Path
from typing import Iterable

from installer.core.paths import PathValidationError, resolve_inside, resource_path, validate_relative_path
from installer.core.security_audit import sha256_file
from installer.models.package import (
    CompatibilitySpec,
    DependencySpec,
    FileSpec,
    ModuleManifest,
    ModuleOption,
    WebSpec,
)
from installer.models.project import ProjectInfo


def default_packages_dir() -> Path:
    """Return the built-in packages directory bundled with EUFI (dev or PyInstaller)."""
    return resource_path("packages")


def _parse_manifest(manifest_path: Path) -> ModuleManifest:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    pkg_dir = manifest_path.parent

    compat_raw = raw.get("compatibility", {})
    compat = CompatibilitySpec(
        platforms=list(compat_raw.get("platforms", [])),
        frameworks=list(compat_raw.get("frameworks", [])),
        boards=list(compat_raw.get("boards", [])),
        min_flash_mb=int(compat_raw.get("min_flash_mb", 4)),
        notes=str(compat_raw.get("notes", "")),
    )

    deps_raw = raw.get("dependencies", {})
    deps = DependencySpec(
        modules=list(deps_raw.get("modules", [])),
        pio_lib_deps=list(deps_raw.get("pio_lib_deps", [])),
        build_flags=list(deps_raw.get("build_flags", [])),
    )

    files = [
        FileSpec(
            source=str(f["source"]),
            target=str(f["target"]),
            kind=str(f.get("kind", "code")),
        )
        for f in raw.get("files", [])
    ]

    web_raw = raw.get("web", {})
    web = WebSpec(
        has_ui=bool(web_raw.get("has_ui", False)),
        section_id=str(web_raw.get("section_id", "")),
        section_title=str(web_raw.get("section_title", "")),
        api_endpoints=list(web_raw.get("api_endpoints", [])),
    )

    options = [
        ModuleOption(
            key=str(o["key"]),
            label=str(o["label"]),
            option_type=str(o.get("type", "string")),
            default=o.get("default"),
            description=str(o.get("description", "")),
            choices=list(o.get("choices", [])),
            min_value=o.get("min"),
            max_value=o.get("max"),
        )
        for o in raw.get("options", [])
    ]

    checksums = dict(raw.get("checksums", {}))
    trust_level = str(raw.get("trust_level", "third-party"))
    verification_warnings: list[str] = []
    verified = True

    if trust_level != "official":
        verified = False
        verification_warnings.append(
            "Third-party package: treat as untrusted until reviewed. Inspect all planned file changes before installing."
        )

    seen_targets: set[str] = set()
    for fspec in files:
        # Validate target path syntax (must be strictly relative, no traversal/absolute/UNC/drive)
        try:
            norm_target = "/".join(validate_relative_path(fspec.target))
        except PathValidationError as exc:
            verified = False
            verification_warnings.append(f"Invalid manifest target '{fspec.target}': {exc}")
            continue

        norm_target_key = norm_target.lower()
        if norm_target_key in seen_targets:
            verified = False
            verification_warnings.append(f"Duplicate target path in manifest: '{fspec.target}'")
        seen_targets.add(norm_target_key)

        # Validate source path is strictly confined inside pkg_dir (and reject external symlinks)
        try:
            src_path = resolve_inside(pkg_dir, fspec.source)
        except PathValidationError as exc:
            verified = False
            verification_warnings.append(f"Invalid manifest source '{fspec.source}': {exc}")
            continue

        if not src_path.is_file():
            verified = False
            verification_warnings.append(f"Missing package file: {fspec.source}")
            continue
        if fspec.source in checksums:
            actual = sha256_file(src_path)
            if actual != checksums[fspec.source]:
                verified = False
                verification_warnings.append(
                    f"Checksum mismatch for {fspec.source} (expected {checksums[fspec.source][:12]}..., got {actual[:12]}...)."
                )

    return ModuleManifest(
        id=str(raw["id"]),
        name=str(raw["name"]),
        version=str(raw["version"]),
        description=str(raw.get("description", "")),
        category=str(raw.get("category", "general")),
        trust_level=trust_level,
        author=str(raw.get("author", "Unknown")),
        required=bool(raw.get("required", False)),
        compatibility=compat,
        dependencies=deps,
        files=files,
        web=web,
        options=options,
        cpp_header=str(raw.get("cpp", {}).get("header", "")),
        cpp_class=str(raw.get("cpp", {}).get("class", "")),
        cpp_instance=str(raw.get("cpp", {}).get("instance", "")),
        cpp_define=str(raw.get("cpp", {}).get("define", "")),
        package_dir=str(pkg_dir),
        checksums=checksums,
        verified=verified,
        verification_warnings=verification_warnings,
    )


class ModuleCatalog:
    """Discovers and resolves installable firmware module packages."""

    def __init__(self, packages_dirs: Iterable[Path] | None = None) -> None:
        self._dirs = [Path(d) for d in (packages_dirs or [default_packages_dir()])]
        self._modules: dict[str, ModuleManifest] = {}
        self.reload()

    def reload(self) -> None:
        self._modules.clear()
        for base in self._dirs:
            if not base.is_dir():
                continue
            for manifest_path in sorted(base.glob("*/manifest.json")):
                manifest = _parse_manifest(manifest_path)
                self._modules[manifest.id] = manifest

    def list_modules(self) -> list[ModuleManifest]:
        # Put eufi-core first, then alphabetical by category & name
        return sorted(
            self._modules.values(),
            key=lambda m: (0 if m.id == "eufi-core" else 1, m.category, m.name),
        )

    def get(self, module_id: str) -> ModuleManifest:
        if module_id not in self._modules:
            raise KeyError(f"Unknown module ID: '{module_id}'")
        return self._modules[module_id]

    def has(self, module_id: str) -> bool:
        return module_id in self._modules

    def is_compatible(self, module: ModuleManifest, project: ProjectInfo) -> tuple[bool, list[str]]:
        """Check if a module is compatible with the detected project."""
        reasons: list[str] = []
        compat = module.compatibility

        if compat.platforms:
            plat = project.detected_platform.lower()
            if not any(p.lower() in plat for p in compat.platforms):
                reasons.append(
                    f"Requires platform in {compat.platforms}, detected '{project.detected_platform or 'none'}'."
                )

        if compat.frameworks:
            fws = [f.strip().lower() for f in project.detected_framework.split(",") if f.strip()]
            if not any(f.lower() in fws for f in compat.frameworks):
                reasons.append(
                    f"Requires framework in {compat.frameworks}, detected '{project.detected_framework or 'none'}'."
                )

        if compat.boards and project.board_family and project.board_family != "unknown":
            if not any(
                fnmatch.fnmatch(project.board_family.lower(), pat.lower())
                or fnmatch.fnmatch(project.detected_board.lower(), pat.lower())
                for pat in compat.boards
            ):
                reasons.append(
                    f"Board '{project.detected_board}' ({project.board_family}) does not match {compat.boards}."
                )

        return (len(reasons) == 0, reasons)

    def resolve_dependencies(self, selected_ids: list[str]) -> tuple[list[str], list[str]]:
        """Resolve all transitive dependencies in topological install order.

        Returns (ordered_module_ids, auto_added_dependency_ids).
        """
        selected_set = set(selected_ids)
        visited: set[str] = set()
        visiting: set[str] = set()
        ordered: list[str] = []

        def visit(mid: str) -> None:
            if mid in visited:
                return
            if mid in visiting:
                raise ValueError(f"Circular module dependency detected involving '{mid}'")
            manifest = self.get(mid)
            visiting.add(mid)
            for dep in sorted(manifest.dependencies.modules):
                visit(dep)
            visiting.remove(mid)
            visited.add(mid)
            ordered.append(mid)

        for mid in sorted(selected_set):
            visit(mid)

        auto_added = [mid for mid in ordered if mid not in selected_set]
        return ordered, auto_added

    def find_dependents(self, target_ids: set[str], installed_ids: set[str]) -> dict[str, list[str]]:
        """Find installed modules that depend on any module being uninstalled."""
        blockers: dict[str, list[str]] = {}
        remaining = installed_ids - target_ids
        for mid in remaining:
            if not self.has(mid):
                continue
            manifest = self.get(mid)
            needed = [d for d in manifest.dependencies.modules if d in target_ids]
            if needed:
                blockers[mid] = needed
        return blockers
