"""Versioned firmware module package discovery, validation, and dependency resolution."""

from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path
from typing import Any, Iterable

from installer.core.paths import PathValidationError, resolve_inside, resource_path, validate_relative_path
from installer.core.security_audit import sha256_file
from installer.models.package import (
    COMPAT_COMPATIBLE,
    COMPAT_INCOMPATIBLE,
    COMPAT_UNKNOWN,
    KNOWN_CAPABILITIES,
    CompatibilitySpec,
    DependencySpec,
    FileSpec,
    ModuleCompatibility,
    ModuleManifest,
    ModuleOption,
    WebSpec,
)
from installer.models.project import ProjectInfo

_FLASH_SIZE_RE = re.compile(r"^\s*(\d+)\s*mb?\s*$", re.IGNORECASE)
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.\-]+)?$")
_MODULE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9\-_]{1,63}$")

# Conservative known physical flash defaults (MB) for common official board IDs
_KNOWN_BOARD_FLASH_MB: dict[str, int] = {
    "esp32dev": 4,
    "esp32-s3-devkitc-1": 8,
    "esp32-s2-saola-1": 4,
    "esp32-c3-devkitm-1": 4,
    "esp32-c6-devkitc-1": 4,
    "nodemcu-32s": 4,
    "wemos_d1_mini32": 4,
    "lolin32": 4,
    "nodemcuv2": 4,
    "d1_mini": 4,
    "esp01": 1,
    "esp01_1m": 1,
}

# Capability name -> diagnostics.capabilities key mapping
_CAPABILITY_KEYS: dict[str, str] = {
    "wifi": "supported_platform",
    "nvs": "nvs_supported",
    "littlefs": "littlefs_supported",
    "ota": "ota_supported",
    "nat": "nat_routing_enabled",
    "ble": "ble_supported",
    "psram": "psram_supported",
}


def default_packages_dir() -> Path:
    """Return the built-in packages directory bundled with EUFI (dev or PyInstaller)."""
    return resource_path("packages")


def _parse_manifest(manifest_path: Path) -> ModuleManifest:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    pkg_dir = manifest_path.parent

    compat_raw = raw.get("compatibility", {})
    compat_warnings: list[str] = []
    if not isinstance(compat_raw, dict):
        compat_warnings.append("Manifest 'compatibility' section must be an object.")
        compat_raw = {}

    def _non_neg_int(field_name: str, default: int) -> int:
        val = compat_raw.get(field_name, default)
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            compat_warnings.append(
                f"Invalid compatibility.{field_name} value '{val}': must be a non-negative integer."
            )
            return -1
        return val

    min_flash_mb = _non_neg_int("min_flash_mb", 4)
    min_ram_kb = _non_neg_int("min_ram_kb", 0)
    min_app_part_kb = _non_neg_int("min_app_partition_kb", 0)

    req_caps = [str(c).strip().lower() for c in compat_raw.get("required_capabilities", [])]
    for cap in req_caps:
        if cap not in KNOWN_CAPABILITIES:
            compat_warnings.append(f"Unknown required capability in manifest: '{cap}'.")

    boards_list = [str(b) for b in compat_raw.get("boards", [])]
    exclude_boards = [str(b) for b in compat_raw.get("exclude_boards", [])]
    contradictory = {b.lower() for b in boards_list} & {b.lower() for b in exclude_boards}
    if contradictory:
        compat_warnings.append(
            f"Contradictory compatibility boards/exclude_boards entries: {sorted(contradictory)}."
        )

    compat = CompatibilitySpec(
        platforms=[str(p) for p in compat_raw.get("platforms", [])],
        frameworks=[str(f) for f in compat_raw.get("frameworks", [])],
        families=[str(f).lower() for f in compat_raw.get("families", [])],
        boards=boards_list,
        exclude_boards=exclude_boards,
        required_capabilities=req_caps,
        min_flash_mb=min_flash_mb,
        min_ram_kb=min_ram_kb,
        min_app_partition_kb=min_app_part_kb,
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
    verification_warnings: list[str] = list(compat_warnings)

    mod_id_str = str(raw.get("id", "")).strip()
    mod_ver_str = str(raw.get("version", "")).strip()
    if not _MODULE_ID_RE.match(mod_id_str):
        verification_warnings.append(f"Invalid module id '{mod_id_str}': must be lowercase alphanumeric/hyphen.")
    if not _SEMVER_RE.match(mod_ver_str):
        verification_warnings.append(f"Invalid semver version '{mod_ver_str}' in manifest.")

    for opt in options:
        if opt.option_type == "select" and opt.choices and opt.default not in opt.choices:
            verification_warnings.append(
                f"Option '{opt.key}' default '{opt.default}' is not in choices {opt.choices}."
            )
        if opt.option_type == "int" and isinstance(opt.default, int) and not isinstance(opt.default, bool):
            if opt.min_value is not None and opt.default < opt.min_value:
                verification_warnings.append(f"Option '{opt.key}' default {opt.default} < min {opt.min_value}.")
            if opt.max_value is not None and opt.default > opt.max_value:
                verification_warnings.append(f"Option '{opt.key}' default {opt.default} > max {opt.max_value}.")

    verified = len(verification_warnings) == 0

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

    @staticmethod
    def _infer_project_flash_mb(project: ProjectInfo) -> int | None:
        if project.detected_flash_mb is not None:
            return project.detected_flash_mb
        for env in project.environments:
            if env.name == project.selected_env or not project.selected_env:
                raw_fs = env.raw_options.get("board_upload.flash_size", "") or env.raw_options.get(
                    "board_build.flash_size", ""
                )
                m = _FLASH_SIZE_RE.match(raw_fs)
                if m:
                    return int(m.group(1))
                break
        board_key = project.detected_board.strip().lower()
        return _KNOWN_BOARD_FLASH_MB.get(board_key)

    def evaluate_compatibility(
        self,
        module: ModuleManifest,
        project: ProjectInfo,
        capabilities: dict[str, Any] | None = None,
    ) -> ModuleCompatibility:
        """Evaluate 3-state per-module compatibility: compatible, incompatible, or unknown."""
        incompat_reasons: list[str] = []
        unknown_factors: list[str] = []
        missing_caps: list[str] = []
        compat = module.compatibility

        # 1. Validate manifest compatibility fields themselves
        if compat.min_flash_mb < 0 or compat.min_ram_kb < 0 or compat.min_app_partition_kb < 0:
            incompat_reasons.append("Manifest contains invalid negative hardware requirement.")
        contradictory = {b.lower() for b in compat.boards} & {b.lower() for b in compat.exclude_boards}
        if contradictory:
            incompat_reasons.append(
                f"Manifest has contradictory boards/exclude_boards: {sorted(contradictory)}."
            )

        # 2. Platform check
        if compat.platforms:
            plat = project.detected_platform.strip().lower()
            if not plat:
                unknown_factors.append("Target platform could not be determined from project.")
            elif not any(p.lower() in plat for p in compat.platforms):
                incompat_reasons.append(
                    f"Requires platform in {compat.platforms}, detected '{project.detected_platform}'."
                )

        # 3. Framework check
        if compat.frameworks:
            fws = [f.strip().lower() for f in project.detected_framework.split(",") if f.strip()]
            if not fws:
                unknown_factors.append("Target framework could not be determined from project.")
            elif not any(f.lower() in fws for f in compat.frameworks):
                incompat_reasons.append(
                    f"Requires framework in {compat.frameworks}, detected '{project.detected_framework}'."
                )

        # 4. Explicit board/family exclusions
        board_lower = project.detected_board.strip().lower()
        family_lower = project.board_family.strip().lower()
        if compat.exclude_boards:
            for pat in compat.exclude_boards:
                pat_l = pat.lower()
                if (board_lower and fnmatch.fnmatch(board_lower, pat_l)) or (
                    family_lower and family_lower != "unknown" and fnmatch.fnmatch(family_lower, pat_l)
                ):
                    incompat_reasons.append(
                        f"Board '{project.detected_board}' ({project.board_family}) is explicitly excluded by {module.id}."
                    )
                    break

        # 5. Family / board match (never claim COMPATIBLE when board/family is unknown)
        if compat.families or compat.boards:
            if not family_lower or family_lower == "unknown":
                if board_lower and compat.boards and any(
                    fnmatch.fnmatch(board_lower, pat.lower()) for pat in compat.boards
                ):
                    pass
                else:
                    unknown_factors.append(
                        f"Board family is unknown ('{project.detected_board or 'none'}'); cannot confirm compatibility."
                    )
            else:
                fam_ok = (not compat.families) or (family_lower in compat.families)
                board_ok = (not compat.boards) or any(
                    fnmatch.fnmatch(family_lower, pat.lower())
                    or (board_lower and fnmatch.fnmatch(board_lower, pat.lower()))
                    for pat in compat.boards
                )
                if not (fam_ok and board_ok):
                    allowed = compat.families or compat.boards
                    incompat_reasons.append(
                        f"Board '{project.detected_board}' (family '{project.board_family}') is not in supported list {allowed}."
                    )

        # 6. Physical flash size check (min_flash_mb) vs app partition size (min_app_partition_kb)
        if compat.min_flash_mb > 0:
            flash_mb = self._infer_project_flash_mb(project)
            if flash_mb is None:
                unknown_factors.append(
                    f"Physical flash size is unknown; module requires at least {compat.min_flash_mb} MB."
                )
            elif flash_mb < compat.min_flash_mb:
                incompat_reasons.append(
                    f"Requires at least {compat.min_flash_mb} MB flash, detected {flash_mb} MB."
                )

        if compat.min_app_partition_kb > 0:
            if project.detected_app_partition_kb is None:
                unknown_factors.append(
                    f"App partition size is unknown; module requires >= {compat.min_app_partition_kb} KB."
                )
            elif project.detected_app_partition_kb < compat.min_app_partition_kb:
                incompat_reasons.append(
                    f"App partition size ({project.detected_app_partition_kb} KB) is below module requirement ({compat.min_app_partition_kb} KB)."
                )

        # 7. Required capabilities check (when capabilities dict is provided)
        if compat.required_capabilities and capabilities is not None:
            for cap in compat.required_capabilities:
                cap_key = _CAPABILITY_KEYS.get(cap, f"{cap}_supported")
                val = capabilities.get(cap_key)
                if val is False:
                    missing_caps.append(cap)
                    incompat_reasons.append(
                        f"Required capability '{cap}' is not available on this project/partition configuration."
                    )
                elif val is None:
                    unknown_factors.append(
                        f"Required capability '{cap}' could not be verified automatically."
                    )

        if incompat_reasons:
            return ModuleCompatibility(
                module_id=module.id,
                status=COMPAT_INCOMPATIBLE,
                reasons=incompat_reasons,
                missing_capabilities=missing_caps,
                unknown_factors=unknown_factors,
            )
        if unknown_factors:
            return ModuleCompatibility(
                module_id=module.id,
                status=COMPAT_UNKNOWN,
                reasons=unknown_factors,
                missing_capabilities=missing_caps,
                unknown_factors=unknown_factors,
            )
        return ModuleCompatibility(
            module_id=module.id,
            status=COMPAT_COMPATIBLE,
            reasons=[],
            missing_capabilities=[],
            unknown_factors=[],
        )

    def is_compatible(self, module: ModuleManifest, project: ProjectInfo) -> tuple[bool, list[str]]:
        """Backward-compatible boolean wrapper around evaluate_compatibility()."""
        res = self.evaluate_compatibility(module, project)
        return (res.status == COMPAT_COMPATIBLE, list(res.reasons))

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

    def validate_catalog(self) -> list[str]:
        """Validate cross-module catalog integrity: missing deps, cycles, warnings, and target collisions."""
        issues: list[str] = []
        target_owners: dict[str, str] = {}

        for m in self.list_modules():
            for w in m.verification_warnings:
                issues.append(f"[{m.id}] {w}")
            for dep in m.dependencies.modules:
                if dep not in self._modules:
                    issues.append(f"[{m.id}] Missing dependency module '{dep}'.")
            try:
                self.resolve_dependencies([m.id])
            except (KeyError, ValueError) as exc:
                issues.append(f"[{m.id}] Dependency graph error: {exc}")
            for fspec in m.files:
                key = fspec.target.strip().replace("\\", "/").lower()
                if key in target_owners and target_owners[key] != m.id:
                    issues.append(
                        f"Target path collision on '{fspec.target}' between '{target_owners[key]}' and '{m.id}'."
                    )
                else:
                    target_owners[key] = m.id
        return issues
