"""Idempotent, reversible firmware module installation & uninstallation engine."""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from installer import __version__ as INSTALLER_VERSION
from installer.core.atomic_io import atomic_write_bytes, atomic_write_text
from installer.core.backup import create_backup, restore_backup
from installer.core.catalog import ModuleCatalog
from installer.core.detector import detect_project
from installer.core.diagnostics import diagnose_project
from installer.core.file_lock import check_file_writable
from installer.core.journal import OperationJournal
from installer.core.operation_logger import OperationLogger
from installer.core.paths import PathValidationError, resolve_inside, validate_relative_path
from installer.core.platformio_runner import run_build_test
from installer.core.security_audit import redact_data, redact_text, sha256_bytes, sha256_file
from installer.core.source_patcher import inject_eufi_into_source, strip_eufi_from_source
from installer.core.web_bundler import generate_littlefs_assets, generate_progmem_header
from installer.models.errors import (
    COMPATIBILITY_UNKNOWN,
    CONFLICT_DETECTED,
    EufiError,
    MODULE_INCOMPATIBLE,
    classify_exception,
)
from installer.models.package import (
    COMPAT_INCOMPATIBLE,
    COMPAT_UNKNOWN,
    ModuleManifest,
)
from installer.models.plan import ConflictItem, InstallPlan, PlannedFileAction
from installer.models.project import ProjectInfo
from installer.models.state import InstalledModuleRecord, OperationReport, ProjectState

MANAGED_START = "; >>> EUFI MANAGED START"
MANAGED_END = "; <<< EUFI MANAGED END"
MANAGED_INLINE_TAG = "; [eufi-managed]"
PLATFORM_BACKUP_PREFIX = "; [eufi-backup-platform] "
PIOARDUINO_PLATFORM_URL = (
    "https://github.com/pioarduino/platform-espressif32/releases/download/53.03.13/platform-espressif32.zip"
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _state_path(root: Path) -> Path:
    return root / ".eufi" / "state.json"


CURRENT_STATE_SCHEMA_VERSION = 1


class StateError(ValueError):
    """Raised when .eufi/state.json is corrupted, invalid, or uses an unsupported schema version."""

    def __init__(self, message: str, *, code: str = "STATE_CORRUPTED", status: str = "corrupted") -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass
class StateInspection:
    """Explicit classification of .eufi/state.json: missing, valid, migrated, invalid, or corrupted."""

    status: str  # "missing" | "valid" | "migrated" | "invalid" | "corrupted"
    state: ProjectState | None
    schema_version: int | None = None
    backup_path: str = ""
    error: str = ""


def _validate_state_payload(raw: Any) -> tuple[int, dict[str, Any]]:
    """Validate structure and schema_version of a parsed state.json payload."""
    if not isinstance(raw, dict):
        raise StateError(
            "state.json root must be a JSON object.",
            code="STATE_INVALID",
            status="invalid",
        )

    raw_ver = raw.get("schema_version")
    if raw_ver is None:
        # Legacy v0 state file without explicit schema_version
        schema_ver = 0
    elif isinstance(raw_ver, bool) or not isinstance(raw_ver, int):
        raise StateError(
            f"state.json 'schema_version' must be an integer, got {type(raw_ver).__name__}.",
            code="STATE_INVALID",
            status="invalid",
        )
    else:
        schema_ver = raw_ver

    if schema_ver < 0 or schema_ver > CURRENT_STATE_SCHEMA_VERSION:
        raise StateError(
            f"Unsupported state.json schema_version={schema_ver} (supported <= {CURRENT_STATE_SCHEMA_VERSION}).",
            code="STATE_UNSUPPORTED_VERSION",
            status="invalid",
        )

    modules = raw.get("modules", {})
    if not isinstance(modules, dict):
        raise StateError(
            "state.json 'modules' must be an object.",
            code="STATE_INVALID",
            status="invalid",
        )
    for mid, mdata in modules.items():
        if not isinstance(mid, str) or not isinstance(mdata, dict):
            raise StateError(
                f"state.json module entry '{mid}' must be an object.",
                code="STATE_INVALID",
                status="invalid",
            )
        mf = mdata.get("managed_files", {})
        if not isinstance(mf, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in mf.items()
        ):
            raise StateError(
                f"state.json managed_files for '{mid}' must map strings to strings.",
                code="STATE_INVALID",
                status="invalid",
            )

    gen = raw.get("generated_files", {})
    if not isinstance(gen, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in gen.items()
    ):
        raise StateError(
            "state.json 'generated_files' must map strings to strings.",
            code="STATE_INVALID",
            status="invalid",
        )

    return schema_ver, raw


def inspect_project_state(
    project_root: str | Path, *, migrate: bool = True
) -> StateInspection:
    """Inspect .eufi/state.json and distinguish missing, valid, migrated, invalid, and corrupted states."""
    root = Path(project_root).expanduser().resolve()
    sp = _state_path(root)
    if not sp.is_file():
        return StateInspection(
            status="missing",
            state=ProjectState(
                schema_version=CURRENT_STATE_SCHEMA_VERSION,
                installer_version=INSTALLER_VERSION,
            ),
            schema_version=None,
        )

    try:
        raw_text = sp.read_text(encoding="utf-8")
    except OSError as exc:
        return StateInspection(
            status="corrupted",
            state=None,
            error=f"Cannot read state.json: {exc}",
        )

    if not raw_text.strip():
        return StateInspection(
            status="corrupted",
            state=None,
            error="state.json is empty.",
        )

    try:
        parsed = json.loads(raw_text)
    except ValueError as exc:
        return StateInspection(
            status="corrupted",
            state=None,
            error=f"state.json contains invalid or truncated JSON: {exc}",
        )

    try:
        schema_ver, payload = _validate_state_payload(parsed)
    except StateError as exc:
        return StateInspection(
            status=exc.status,
            state=None,
            schema_version=parsed.get("schema_version") if isinstance(parsed, dict) and isinstance(parsed.get("schema_version"), int) else None,
            error=str(exc),
        )

    if schema_ver < CURRENT_STATE_SCHEMA_VERSION:
        # Preserve original state file before migrating; never fabricate unknown fields
        backup_path = ""
        if migrate:
            bak_file = sp.parent / f"state.v{schema_ver}.bak.json"
            atomic_write_text(bak_file, raw_text, encoding="utf-8")
            backup_path = str(bak_file)
        migrated_payload = dict(payload)
        migrated_payload["schema_version"] = CURRENT_STATE_SCHEMA_VERSION
        state = ProjectState.from_dict(migrated_payload)
        if migrate:
            save_project_state(root, state)
        return StateInspection(
            status="migrated",
            state=state,
            schema_version=CURRENT_STATE_SCHEMA_VERSION,
            backup_path=backup_path,
        )

    return StateInspection(
        status="valid",
        state=ProjectState.from_dict(payload),
        schema_version=schema_ver,
    )


def load_project_state(project_root: str | Path) -> ProjectState:
    """Load validated project state, migrating older schemas with backup or raising StateError."""
    result = inspect_project_state(project_root, migrate=True)
    if result.status in {"missing", "valid", "migrated"} and result.state is not None:
        return result.state
    code = "STATE_CORRUPTED" if result.status == "corrupted" else "STATE_INVALID"
    raise StateError(
        result.error or f"Invalid state.json (status={result.status}).",
        code=code,
        status=result.status,
    )


def save_project_state(project_root: str | Path, state: ProjectState) -> None:
    root = Path(project_root).expanduser().resolve()
    sp = _state_path(root)
    state.schema_version = CURRENT_STATE_SCHEMA_VERSION
    state.updated_at = _utc_now()
    state.installer_version = INSTALLER_VERSION
    atomic_write_text(sp, json.dumps(state.to_dict(), indent=2), encoding="utf-8")


def _make_diff_preview(old_text: str, new_text: str, rel_path: str, max_lines: int = 40) -> str:
    diff = list(
        difflib.unified_diff(
            old_text.splitlines(),
            new_text.splitlines(),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
            lineterm="",
        )
    )
    if len(diff) > max_lines:
        diff = diff[:max_lines] + [f"... ({len(diff) - max_lines} more diff lines)"]
    return "\n".join(diff)


def _strip_eufi_managed_lines(ini_text: str) -> str:
    """Remove previously injected EUFI managed blocks/lines and restore backed-up platform lines."""
    lines = ini_text.splitlines()
    out: list[str] = []
    inside_block = False
    for line in lines:
        stripped = line.strip()
        if stripped == MANAGED_START:
            inside_block = True
            continue
        if stripped == MANAGED_END:
            inside_block = False
            continue
        if inside_block:
            continue
        if MANAGED_INLINE_TAG in line:
            continue
        if stripped.startswith(PLATFORM_BACKUP_PREFIX):
            # Restore user's original platform line verbatim
            out.append(line.replace(PLATFORM_BACKUP_PREFIX, "", 1))
            continue
        out.append(line)
    # Trim trailing excessive blank lines
    result = "\n".join(out).rstrip() + "\n"
    return result


def _patch_platformio_ini(
    ini_text: str,
    env_name: str,
    lib_deps: list[str],
    build_flags: list[str],
    use_littlefs: bool = False,
    upgrade_platform_for_nat: bool = False,
) -> str:
    """Cleanly apply or remove EUFI settings in platformio.ini without clobbering user entries."""
    cleaned = _strip_eufi_managed_lines(ini_text)
    if not lib_deps and not build_flags and not use_littlefs and not upgrade_platform_for_nat:
        return cleaned

    lines = cleaned.splitlines()
    target_header = f"[env:{env_name}]"
    sec_start = -1
    sec_end = len(lines)

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped == target_header:
            sec_start = idx
            continue
        if sec_start != -1 and stripped.startswith("[") and stripped.endswith("]"):
            sec_end = idx
            break

    if sec_start == -1:
        # Section not found; return cleaned text safely without guessing
        return cleaned

    section_lines = lines[sec_start:sec_end]

    # Reversible platform upgrade to Arduino-ESP32 3.x (pioarduino) when NAT Router requires NAPT
    if upgrade_platform_for_nat:
        new_sec: list[str] = []
        upgraded = False
        for ln in section_lines:
            if not upgraded and re.match(r"^\s*platform\s*=", ln):
                if "pioarduino" in ln.lower():
                    new_sec.append(ln)
                else:
                    new_sec.append(f"{PLATFORM_BACKUP_PREFIX}{ln}")
                    new_sec.append(f"platform = {PIOARDUINO_PLATFORM_URL} {MANAGED_INLINE_TAG}")
                upgraded = True
            else:
                new_sec.append(ln)
        section_lines = new_sec

    def _inject_list_option(sec: list[str], key: str, values: list[str]) -> tuple[list[str], bool]:
        if not values:
            return sec, False
        key_re = re.compile(rf"^\s*{re.escape(key)}\s*=")
        key_idx = -1
        for i, ln in enumerate(sec):
            if key_re.match(ln):
                key_idx = i
                break
        if key_idx == -1:
            return sec, False

        # Find end of existing multiline value for this key
        insert_at = key_idx + 1
        existing_values: set[str] = set()
        first_val = sec[key_idx].split("=", 1)[1].strip()
        if first_val:
            existing_values.add(first_val)
        while insert_at < len(sec):
            nxt = sec[insert_at]
            if nxt.startswith((" ", "\t")) or not nxt.strip():
                if nxt.strip():
                    existing_values.add(nxt.strip())
                insert_at += 1
            else:
                break

        to_insert = [
            f"    {val} {MANAGED_INLINE_TAG}"
            for val in values
            if val not in existing_values
        ]
        if not to_insert:
            return sec, True
        return sec[:insert_at] + to_insert + sec[insert_at:], True

    section_lines, injected_deps = _inject_list_option(section_lines, "lib_deps", lib_deps)
    section_lines, injected_flags = _inject_list_option(section_lines, "build_flags", build_flags)

    has_fs = any(
        re.match(r"^\s*board_build\.filesystem\s*=", ln) for ln in section_lines
    )

    managed_block: list[str] = []
    if lib_deps and not injected_deps:
        managed_block.append("lib_deps =")
        for dep in lib_deps:
            managed_block.append(f"    {dep}")
    if build_flags and not injected_flags:
        managed_block.append("build_flags =")
        for flag in build_flags:
            managed_block.append(f"    {flag}")
    if use_littlefs and not has_fs:
        managed_block.append("board_build.filesystem = littlefs")
    elif not use_littlefs:
        has_lib_ignore = any(
            re.match(r"^\s*lib_ignore\s*=", ln) for ln in section_lines
        )
        if not has_lib_ignore:
            managed_block.append("lib_ignore = LittleFS")
    if upgrade_platform_for_nat:
        has_plat_pkgs = any(
            re.match(r"^\s*platform_packages\s*=", ln) for ln in section_lines
        )
        if not has_plat_pkgs:
            managed_block.append("platform_packages =")
            managed_block.append("    platformio/toolchain-xtensa-esp-elf@>=13.2.0")

    if managed_block:
        # Remove trailing empty lines inside section before appending managed block
        while section_lines and not section_lines[-1].strip():
            section_lines.pop()
        section_lines.append(MANAGED_START)
        section_lines.extend(managed_block)
        section_lines.append(MANAGED_END)

    new_lines = lines[:sec_start] + section_lines + ([""] if sec_end < len(lines) else []) + lines[sec_end:]
    return "\n".join(new_lines).rstrip() + "\n"


def _merge_options(
    manifests: list[ModuleManifest],
    user_options: dict[str, dict[str, Any]] | None,
    saved_state: ProjectState | None = None,
) -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    user_options = user_options or {}
    for m in manifests:
        opts: dict[str, Any] = {}
        for spec in m.options:
            opts[spec.key] = spec.default
        if saved_state and m.id in saved_state.modules:
            for k, v in saved_state.modules[m.id].options.items():
                opts[k] = v
        if m.id in user_options:
            for k, v in user_options[m.id].items():
                opts[k] = v
        merged[m.id] = opts
    return merged


def _generate_library_json(manifests: list[ModuleManifest]) -> str:
    deps: dict[str, str] = {}
    for m in manifests:
        for dep in m.dependencies.pio_lib_deps:
            if "@" in dep:
                name, ver = dep.split("@", 1)
                deps[name.strip()] = ver.strip()
            else:
                deps[dep.strip()] = "*"
    payload = {
        "name": "EUFI",
        "version": INSTALLER_VERSION,
        "description": "ESP Universal Framework Installer managed firmware library",
        "frameworks": "arduino",
        "platforms": "espressif32",
        "dependencies": deps,
        "build": {
            "libArchive": False,
        },
    }
    return json.dumps(payload, indent=2) + "\n"


def _generate_eufi_config_h(
    manifests: list[ModuleManifest],
    options: dict[str, dict[str, Any]],
) -> str:
    lines = [
        "#pragma once",
        "// Auto-generated by ESP Universal Framework Installer. Do not store passwords here.",
        f'#define EUFI_FRAMEWORK_VERSION "{INSTALLER_VERSION}"',
        "",
    ]
    ids = {m.id for m in manifests}
    for m in manifests:
        if m.cpp_define:
            lines.append(f"#define {m.cpp_define} 1")

    core_opts = options.get("eufi-core", {})
    http_port = int(core_opts.get("http_port", 80))
    device_prefix = str(core_opts.get("device_prefix", "eufi"))
    lines.append(f"#define EUFI_HTTP_PORT {http_port}")
    lines.append(f'#define EUFI_DEFAULT_HOSTNAME_PREFIX "{device_prefix}"')

    if "eufi-security" in ids:
        sec_opts = options.get("eufi-security", {})
        rec_pin = int(sec_opts.get("recovery_pin", 0))
        rec_hold = int(sec_opts.get("recovery_hold_ms", 5000))
        session_ttl = int(sec_opts.get("session_ttl_sec", 1800))
        lines.append(f"#define EUFI_RECOVERY_PIN {rec_pin}")
        lines.append(f"#define EUFI_RECOVERY_HOLD_MS {rec_hold}")
        lines.append(f"#define EUFI_SESSION_TTL_SEC {session_ttl}")

    if "eufi-web-dashboard" in ids:
        web_opts = options.get("eufi-web-dashboard", {})
        storage_mode = str(web_opts.get("storage_mode", "progmem")).lower()
        lines.append(
            f"#define EUFI_WEB_USE_LITTLEFS {1 if storage_mode == 'littlefs' else 0}"
        )

    if "eufi-ap" in ids:
        ap_opts = options.get("eufi-ap", {})
        ap_channel = int(ap_opts.get("default_channel", 1))
        ap_max_conn = int(ap_opts.get("max_connections", 4))
        lines.append(f"#define EUFI_AP_DEFAULT_CHANNEL {ap_channel}")
        lines.append(f"#define EUFI_AP_MAX_CONNECTIONS {ap_max_conn}")

    if "eufi-nat-router" in ids:
        nat_opts = options.get("eufi-nat-router", {})
        nat_enabled = bool(nat_opts.get("enabled_by_default", True))
        nat_ap_ip = str(nat_opts.get("ap_subnet_ip", "192.168.4.1"))
        lines.append(f"#define EUFI_NAT_ENABLED_DEFAULT {1 if nat_enabled else 0}")
        lines.append(f'#define EUFI_NAT_AP_IP "{nat_ap_ip}"')

    return "\n".join(lines) + "\n"


def _generate_eufi_framework_h(manifests: list[ModuleManifest]) -> str:
    includes = ['#include "EufiConfig.h"', '#include "EufiCore.h"']
    members: list[str] = []
    getters: list[str] = []
    for m in manifests:
        if m.id == "eufi-core":
            continue
        if m.cpp_header:
            includes.append(f'#include "{m.cpp_header}"')
        if m.cpp_class and m.cpp_instance:
            members.append(f"    {m.cpp_class} {m.cpp_instance};")
            getters.append(f"    {m.cpp_class}& {m.cpp_instance}Module() {{ return {m.cpp_instance}; }}")

    lines = [
        "#pragma once",
        "// Auto-generated facade by ESP Universal Framework Installer.",
        "// Include <EufiFramework.h> in your src/main.cpp and call eufi.begin() / eufi.loop().",
        *includes,
        "",
        "class EufiFramework {",
        "public:",
        "    EufiFramework();",
        "    bool begin();",
        "    void loop();",
        "    EufiKernel& kernel() { return _kernel; }",
        *getters,
        "",
        "private:",
        "    EufiKernel _kernel;",
        *members,
        "    bool _initialized = false;",
        "};",
        "",
        "extern EufiFramework eufi;",
        "",
    ]
    return "\n".join(lines)


def _generate_eufi_framework_cpp(manifests: list[ModuleManifest]) -> str:
    reg_lines: list[str] = []
    for m in manifests:
        if m.id == "eufi-core":
            continue
        if m.cpp_instance:
            reg_lines.append(f"    _kernel.registerModule(&{m.cpp_instance});")

    lines = [
        '#include "EufiFramework.h"',
        "",
        "EufiFramework eufi;",
        "",
        "EufiFramework::EufiFramework() {}",
        "",
        "bool EufiFramework::begin() {",
        "    if (_initialized) {",
        "        return true;",
        "    }",
        *reg_lines,
        "    _initialized = _kernel.begin();",
        "    return _initialized;",
        "}",
        "",
        "void EufiFramework::loop() {",
        "    if (!_initialized) {",
        "        return;",
        "    }",
        "    _kernel.loop();",
        "}",
        "",
    ]
    return "\n".join(lines)


def _integration_snippet() -> str:
    return (
        "#include <Arduino.h>\n"
        "#include <EufiFramework.h>\n\n"
        "void setup() {\n"
        "    Serial.begin(115200);\n"
        "    eufi.begin();\n"
        "}\n\n"
        "void loop() {\n"
        "    eufi.loop();\n"
        "}\n"
    )


class InstallerEngine:
    """Orchestrates preview, backup, idempotent install, uninstall, and verification."""

    def __init__(self, catalog: ModuleCatalog | None = None) -> None:
        self.catalog = catalog or ModuleCatalog()

    def _compute_generated_files(
        self,
        manifests: list[ModuleManifest],
        options: dict[str, dict[str, Any]],
    ) -> dict[str, bytes]:
        generated: dict[str, bytes] = {}
        generated["lib/eufi/library.json"] = _generate_library_json(manifests).encode("utf-8")
        generated["lib/eufi/EufiConfig.h"] = _generate_eufi_config_h(manifests, options).encode("utf-8")
        generated["lib/eufi/EufiFramework.h"] = _generate_eufi_framework_h(manifests).encode("utf-8")
        generated["lib/eufi/EufiFramework.cpp"] = _generate_eufi_framework_cpp(manifests).encode("utf-8")

        ids = {m.id for m in manifests}
        if "eufi-web-dashboard" in ids:
            web_manifest = self.catalog.get("eufi-web-dashboard")
            web_src = Path(web_manifest.package_dir) / "web_src"
            if web_src.is_dir():
                header = generate_progmem_header(web_src)
                generated["lib/eufi/EufiWebAssets.h"] = header.encode("utf-8")
                storage_mode = str(
                    options.get("eufi-web-dashboard", {}).get("storage_mode", "progmem")
                ).lower()
                if storage_mode == "littlefs":
                    for rel_path, gz_bytes in generate_littlefs_assets(web_src).items():
                        generated[rel_path] = gz_bytes

        return generated

    def _tracked_hashes(self, state: ProjectState) -> dict[str, str]:
        tracked: dict[str, str] = dict(state.generated_files)
        for mod in state.modules.values():
            tracked.update(mod.managed_files)
        return tracked

    def preview_install(
        self,
        project_path: str | Path,
        selected_modules: list[str],
        options: dict[str, dict[str, Any]] | None = None,
        selected_env: str | None = None,
        allow_unverified: bool = False,
        overwrite_conflicts: bool = False,
        allow_unknown_compatibility: bool = False,
    ) -> InstallPlan:
        """Compute every file creation, update, patch, skip, and conflict without modifying disk."""
        project: ProjectInfo = detect_project(project_path, selected_env=selected_env)
        root = Path(project.root_path)
        state = load_project_state(root)

        if not selected_modules:
            raise ValueError("Select at least one module to install.")

        # Union already-installed modules (from state.json OR detected in lib/eufi/) with newly selected modules
        existing_installed = [
            mid for mid in project.installed_modules if self.catalog.has(mid)
        ]
        combined_requested = list(
            dict.fromkeys([*existing_installed, *state.modules.keys(), *selected_modules])
        )
        resolved_ids, auto_added = self.catalog.resolve_dependencies(combined_requested)
        manifests = [self.catalog.get(mid) for mid in resolved_ids]
        merged_options = _merge_options(manifests, options, saved_state=state)

        actions: list[PlannedFileAction] = []
        conflicts: list[ConflictItem] = []
        warnings: list[str] = []
        pio_lib_deps: list[str] = []
        build_flags: list[str] = []

        # Compute project diagnostics up front so per-module capabilities can be checked
        diag = diagnose_project(project)

        # Compatibility & package trust verification
        for m in manifests:
            mod_compat = self.catalog.evaluate_compatibility(
                m, project, capabilities=diag.capabilities
            )
            if mod_compat.status == COMPAT_INCOMPATIBLE:
                conflicts.append(
                    ConflictItem(
                        path=f"compatibility:{m.id}",
                        module_id=m.id,
                        reason=f"MODULE_INCOMPATIBLE: {'; '.join(mod_compat.reasons)}",
                        resolution_hint="Module is incompatible with this board/platform/partition layout. Adjust configuration or deselect the module.",
                    )
                )
            elif mod_compat.status == COMPAT_UNKNOWN:
                if not allow_unknown_compatibility:
                    conflicts.append(
                        ConflictItem(
                            path=f"compatibility:{m.id}",
                            module_id=m.id,
                            reason=f"COMPATIBILITY_UNKNOWN: {'; '.join(mod_compat.reasons)}",
                            resolution_hint="Could not verify all requirements automatically. Confirm board/flash settings or use advanced mode with verification build.",
                        )
                    )
                else:
                    for r in mod_compat.reasons:
                        warnings.append(f"[{m.id}] Advanced mode (UNKNOWN compatibility): {r}")
            if not m.verified:
                for w in m.verification_warnings:
                    warnings.append(f"[{m.id}] Security/integrity warning: {w}")
                if not allow_unverified:
                    conflicts.append(
                        ConflictItem(
                            path=f"package:{m.id}",
                            module_id=m.id,
                            reason="Package is third-party or failed checksum verification.",
                            resolution_hint="Review package contents and enable allow_unverified if you trust it.",
                        )
                    )
            for dep in m.dependencies.pio_lib_deps:
                if dep not in pio_lib_deps:
                    pio_lib_deps.append(dep)
            for flag in m.dependencies.build_flags:
                if flag not in build_flags:
                    build_flags.append(flag)

        tracked = self._tracked_hashes(state)
        claimed_targets: dict[str, str] = {}  # normalized lower rel_target -> owner module_id

        # Evaluate package files
        def _evaluate_target(rel_target: str, new_bytes: bytes, module_id: str) -> None:
            # Strict path confinement (never bypassable by overwrite_conflicts)
            try:
                norm_parts = validate_relative_path(rel_target)
                target_path = resolve_inside(root, rel_target)
            except PathValidationError as exc:
                conflicts.append(
                    ConflictItem(
                        path=str(rel_target),
                        module_id=module_id,
                        reason=f"Unsafe target path rejected ({exc.code}): {exc}",
                        resolution_hint="Package target must stay strictly inside the project root without traversal or external symlinks.",
                    )
                )
                actions.append(
                    PlannedFileAction(
                        path=str(rel_target),
                        action="conflict",
                        module_id=module_id,
                        reason=f"Invalid target path: {exc}",
                    )
                )
                return

            norm_key = "/".join(norm_parts).lower()
            if norm_key in claimed_targets:
                prev_owner = claimed_targets[norm_key]
                conflicts.append(
                    ConflictItem(
                        path=rel_target,
                        module_id=module_id,
                        reason=f"Duplicate managed target path collision with '{prev_owner}'.",
                        resolution_hint="Remove or fix conflicting package file target.",
                    )
                )
                actions.append(
                    PlannedFileAction(
                        path=rel_target,
                        action="conflict",
                        module_id=module_id,
                        reason=f"Duplicate target collision with '{prev_owner}'.",
                    )
                )
                return
            claimed_targets[norm_key] = module_id

            new_hash = sha256_bytes(new_bytes)
            if not target_path.exists():
                actions.append(
                    PlannedFileAction(
                        path=rel_target,
                        action="create",
                        module_id=module_id,
                        reason=f"Install file from {module_id}",
                    )
                )
                return

            existing_hash = sha256_file(target_path)
            if existing_hash == new_hash:
                actions.append(
                    PlannedFileAction(
                        path=rel_target,
                        action="skip",
                        module_id=module_id,
                        reason="Already up to date (idempotent).",
                    )
                )
                return

            # Pre-flight writability / open-file lock check (never bypassable by overwrite_conflicts)
            writable, lock_reason = check_file_writable(target_path)
            if not writable:
                conflicts.append(
                    ConflictItem(
                        path=rel_target,
                        module_id=module_id,
                        reason=lock_reason,
                        resolution_hint="Feche o arquivo no editor/IDE (ou remova somente-leitura) e clique em Recalcular Prévia.",
                    )
                )
                actions.append(
                    PlannedFileAction(
                        path=rel_target,
                        action="conflict",
                        module_id=module_id,
                        reason=f"Arquivo bloqueado/aberto: {lock_reason}",
                    )
                )
                return

            prev_tracked_hash = tracked.get(rel_target)
            # If state.json was absent (e.g. git clone) but generated EUFI file is being regenerated
            # during an incremental module addition, allow updating EUFI's own generated facade/config safely.
            is_generated_eufi = rel_target in {
                "lib/eufi/library.json",
                "lib/eufi/EufiConfig.h",
                "lib/eufi/EufiFramework.h",
                "lib/eufi/EufiFramework.cpp",
                "lib/eufi/EufiWebAssets.h",
            }
            if prev_tracked_hash is None and is_generated_eufi and project.has_existing_eufi and not state.modules:
                actions.append(
                    PlannedFileAction(
                        path=rel_target,
                        action="update",
                        module_id=module_id,
                        reason="Regenerate EUFI facade/config for incremental module addition.",
                    )
                )
                return
            if prev_tracked_hash is None:
                if overwrite_conflicts:
                    actions.append(
                        PlannedFileAction(
                            path=rel_target,
                            action="update",
                            module_id=module_id,
                            reason="User explicitly approved overwriting unmanaged file.",
                        )
                    )
                else:
                    conflicts.append(
                        ConflictItem(
                            path=rel_target,
                            module_id=module_id,
                            reason="File already exists and is not managed by EUFI.",
                            resolution_hint="Rename/move the existing file or explicitly approve overwrite.",
                        )
                    )
                    actions.append(
                        PlannedFileAction(
                            path=rel_target,
                            action="conflict",
                            module_id=module_id,
                            reason="Existing unmanaged file would be overwritten.",
                        )
                    )
            elif prev_tracked_hash != existing_hash:
                if overwrite_conflicts:
                    actions.append(
                        PlannedFileAction(
                            path=rel_target,
                            action="update",
                            module_id=module_id,
                            reason="User explicitly approved overwriting locally modified managed file.",
                        )
                    )
                else:
                    conflicts.append(
                        ConflictItem(
                            path=rel_target,
                            module_id=module_id,
                            reason="Managed file was manually modified by the user since last install.",
                            resolution_hint="Back up your edits or explicitly approve overwrite.",
                        )
                    )
                    actions.append(
                        PlannedFileAction(
                            path=rel_target,
                            action="conflict",
                            module_id=module_id,
                            reason="Local user edits detected in managed file.",
                        )
                    )
            else:
                actions.append(
                    PlannedFileAction(
                        path=rel_target,
                        action="update",
                        module_id=module_id,
                        reason=f"Update managed file from {module_id}",
                    )
                )

        for m in manifests:
            pkg_dir = Path(m.package_dir)
            for fspec in m.files:
                try:
                    src_path = resolve_inside(pkg_dir, fspec.source)
                except PathValidationError as exc:
                    conflicts.append(
                        ConflictItem(
                            path=str(fspec.source),
                            module_id=m.id,
                            reason=f"Unsafe package source path rejected ({exc.code}): {exc}",
                            resolution_hint="Package source files must stay strictly inside the package directory.",
                        )
                    )
                    actions.append(
                        PlannedFileAction(
                            path=str(fspec.target),
                            action="conflict",
                            module_id=m.id,
                            reason=f"Invalid source path: {exc}",
                        )
                    )
                    continue
                if not src_path.is_file():
                    conflicts.append(
                        ConflictItem(
                            path=fspec.target,
                            module_id=m.id,
                            reason=f"Source file missing in package: {fspec.source}",
                            resolution_hint="Verify package integrity.",
                        )
                    )
                    continue
                _evaluate_target(fspec.target, src_path.read_bytes(), m.id)

        # Evaluate generated files (facade, config, library.json, web assets)
        generated_files = self._compute_generated_files(manifests, merged_options)
        for rel_target, content_bytes in generated_files.items():
            owner = "eufi-web-dashboard" if "WebAssets" in rel_target or rel_target.startswith("data/eufi/") else "eufi-core"
            _evaluate_target(rel_target, content_bytes, owner)

        # Evaluate platformio.ini managed patch
        if project.project_type == "platformio" and project.selected_env:
            ini_path = root / "platformio.ini"
            old_ini = ini_path.read_text(encoding="utf-8", errors="replace")
            use_littlefs = (
                "eufi-web-dashboard" in resolved_ids
                and str(merged_options.get("eufi-web-dashboard", {}).get("storage_mode", "progmem")).lower() == "littlefs"
            )
            upgrade_nat_platform = (
                "eufi-nat-router" in resolved_ids
                and bool(merged_options.get("eufi-nat-router", {}).get("auto_upgrade_platform", True))
            )
            new_ini = _patch_platformio_ini(
                old_ini,
                env_name=project.selected_env,
                lib_deps=pio_lib_deps,
                build_flags=build_flags,
                use_littlefs=use_littlefs,
                upgrade_platform_for_nat=upgrade_nat_platform,
            )
            if new_ini != old_ini:
                ini_writable, ini_lock_reason = check_file_writable(ini_path)
                if not ini_writable:
                    conflicts.append(
                        ConflictItem(
                            path="platformio.ini",
                            module_id="eufi-core",
                            reason=ini_lock_reason,
                            resolution_hint="Feche platformio.ini em outros editores e recalcule a prévia.",
                        )
                    )
                    actions.append(
                        PlannedFileAction(
                            path="platformio.ini",
                            action="conflict",
                            module_id="eufi-core",
                            reason=f"Arquivo bloqueado/aberto: {ini_lock_reason}",
                        )
                    )
                else:
                    actions.append(
                        PlannedFileAction(
                            path="platformio.ini",
                            action="patch",
                            module_id="eufi-core",
                            reason=f"Add EUFI managed dependencies/flags to [env:{project.selected_env}]",
                            diff_preview=_make_diff_preview(old_ini, new_ini, "platformio.ini"),
                        )
                    )
            else:
                actions.append(
                    PlannedFileAction(
                        path="platformio.ini",
                        action="skip",
                        module_id="eufi-core",
                        reason="platformio.ini already contains required EUFI settings.",
                    )
                )

        # Evaluate non-destructive auto-injection in main source file (e.g. src/main.cpp)
        if project.has_main_source and project.main_source_path:
            try:
                main_path = resolve_inside(root, project.main_source_path)
            except PathValidationError as exc:
                conflicts.append(
                    ConflictItem(
                        path=str(project.main_source_path),
                        module_id="eufi-core",
                        reason=f"Unsafe main source path ({exc.code}): {exc}",
                        resolution_hint="Main source file must reside inside the project directory.",
                    )
                )
                main_path = None
            if main_path is not None and main_path.is_file():
                old_main = main_path.read_text(encoding="utf-8", errors="replace")
                new_main, src_warnings = inject_eufi_into_source(old_main)
                warnings.extend(src_warnings)
                if new_main != old_main:
                    main_writable, main_lock_reason = check_file_writable(main_path)
                    if not main_writable:
                        conflicts.append(
                            ConflictItem(
                                path=project.main_source_path,
                                module_id="eufi-core",
                                reason=main_lock_reason,
                                resolution_hint=f"Feche '{project.main_source_path}' no editor/IDE (ou remova somente-leitura) e tente novamente.",
                            )
                        )
                        actions.append(
                            PlannedFileAction(
                                path=project.main_source_path,
                                action="conflict",
                                module_id="eufi-core",
                                reason=f"Arquivo bloqueado/aberto: {main_lock_reason}",
                            )
                        )
                    else:
                        actions.append(
                            PlannedFileAction(
                                path=project.main_source_path,
                                action="patch",
                                module_id="eufi-core",
                                reason="Auto-insert #include <EufiFramework.h>, eufi.begin(), and eufi.loop() without overwriting user code",
                                diff_preview=_make_diff_preview(old_main, new_main, project.main_source_path),
                            )
                        )
                else:
                    actions.append(
                        PlannedFileAction(
                            path=project.main_source_path,
                            action="skip",
                            module_id="eufi-core",
                            reason="EUFI hooks already present in main source file.",
                        )
                    )

        # Surface OTA / NAT diagnostic warnings relevant to selected modules
        if "eufi-ota" in resolved_ids and not diag.capabilities.get("ota_supported", True):
            warnings.append(
                "OTA Manager selected, but current partition table disables dual-slot OTA. Switch board_build.partitions to default.csv or min_spiffs.csv."
            )
        if "eufi-nat-router" in resolved_ids:
            auto_upg = bool(merged_options.get("eufi-nat-router", {}).get("auto_upgrade_platform", True))
            if not diag.capabilities.get("nat_routing_enabled", False):
                if auto_upg:
                    warnings.append(
                        "Internet Routing (NAT) ativará automaticamente o SDK Arduino-ESP32 3.x (pioarduino) no platformio.ini (reversível na desinstalação). A primeira compilação baixará o novo pacote PlatformIO."
                    )
                else:
                    warnings.append(
                        "Internet Routing (NAT) selecionado com auto_upgrade_platform desativado: o SDK atual não inclui lwIP IP_NAPT; ative a atualização automática ou configure pioarduino."
                    )
        elif "eufi-ap" in resolved_ids and not diag.capabilities.get("nat_routing_enabled", False):
            warnings.append(
                "Access Point Manager supports STA, AP, and AP+STA. Sharing internet (NAT routing) between interfaces is NOT enabled automatically by AP+STA."
            )

        plan_fp = self._compute_plan_fingerprint(
            root=root,
            resolved_modules=resolved_ids,
            target_paths=[a.path for a in actions],
            config_file=project.config_file,
            main_source_path=project.main_source_path,
        )

        return InstallPlan(
            project_root=str(root),
            selected_modules=selected_modules,
            resolved_modules=resolved_ids,
            auto_added_dependencies=auto_added,
            options=merged_options,
            file_actions=actions,
            conflicts=conflicts,
            warnings=warnings,
            pio_lib_deps_to_add=pio_lib_deps,
            build_flags_to_add=build_flags,
            can_proceed=len(conflicts) == 0 and diag.compatible,
            plan_fingerprint=plan_fp,
        )

    @staticmethod
    def _compute_plan_fingerprint(
        *,
        root: Path,
        resolved_modules: list[str],
        target_paths: list[str],
        config_file: str,
        main_source_path: str,
    ) -> str:
        """Compute deterministic SHA-256 fingerprint of project files relevant to this install plan."""
        watch_rel: set[str] = set(target_paths)
        if config_file:
            watch_rel.add(config_file)
        if main_source_path:
            watch_rel.add(main_source_path)
        watch_rel.add(".eufi/state.json")

        snapshot: dict[str, Any] = {
            "modules": list(resolved_modules),
            "files": {},
        }
        for rel in sorted(watch_rel):
            try:
                p = resolve_inside(root, rel)
            except PathValidationError:
                continue
            snapshot["files"][rel] = sha256_file(p) if p.is_file() else None
        return sha256_bytes(json.dumps(snapshot, sort_keys=True).encode("utf-8"))

    def install(
        self,
        project_path: str | Path,
        selected_modules: list[str],
        options: dict[str, dict[str, Any]] | None = None,
        selected_env: str | None = None,
        allow_unverified: bool = False,
        overwrite_conflicts: bool = False,
        allow_unknown_compatibility: bool = False,
        expected_plan_fingerprint: str | None = None,
        run_compile_test: bool = False,
        progress_cb: Callable[[int, str], None] | None = None,
        log_cb: Callable[[str], None] | None = None,
        proc_holder: dict[str, Any] | None = None,
    ) -> OperationReport:
        """Create mandatory backup, install modules idempotently, validate, and report."""
        def _progress(pct: int, msg: str) -> None:
            if progress_cb:
                try:
                    progress_cb(pct, msg)
                except Exception:  # noqa: BLE001
                    pass

        started_at = _utc_now()
        _progress(8, "Analisando projeto e verificando travas de arquivos...")
        project = detect_project(project_path, selected_env=selected_env)
        root = Path(project.root_path)
        op_log = OperationLogger(root, "install")
        op_log.set_metadata(
            selected_modules=selected_modules,
            selected_env=project.selected_env or selected_env or "",
            board=project.detected_board,
            board_family=project.board_family,
        )
        op_log.record_stage("detect", "ok", f"Detected {project.project_type} ({project.board_family})")

        plan = self.preview_install(
            project_path=root,
            selected_modules=selected_modules,
            options=options,
            selected_env=project.selected_env or selected_env,
            allow_unverified=allow_unverified,
            overwrite_conflicts=overwrite_conflicts,
            allow_unknown_compatibility=allow_unknown_compatibility,
        )
        op_log.record_stage("preview", "ok", f"Resolved modules: {', '.join(plan.resolved_modules)}")

        report = OperationReport(
            operation="install",
            success=False,
            started_at=started_at,
            finished_at=started_at,
            project_root=str(root),
            modules_affected=list(plan.resolved_modules),
            warnings=list(plan.warnings),
            integration_snippet=_integration_snippet(),
            operation_id=op_log.operation_id,
            diagnostic_id=op_log.diagnostic_id,
            operation_stage="preview",
            mutated_project=False,
        )

        if expected_plan_fingerprint and plan.plan_fingerprint != expected_plan_fingerprint:
            report.operation_stage = "preview"
            report.mutated_project = False
            report.install_status = "blocked"
            report.build_status = "not_run"
            msg = "O projeto foi alterado após o preview; o plano anterior foi invalidado por segurança."
            report.errors.append(msg)
            err_obj = EufiError(
                code=CONFLICT_DETECTED,
                category="filesystem",
                severity="error",
                message=msg,
                details=f"expected_plan_fingerprint={expected_plan_fingerprint[:12]}..., actual={plan.plan_fingerprint[:12]}...",
                probable_cause="Um arquivo monitorado (platformio.ini, src/main.cpp, state.json ou destino) mudou entre o preview e a instalação.",
                suggested_action="Execute um novo preview para revisar as alterações atualizadas antes de instalar.",
                recoverable=True,
                retryable=True,
                operation_stage="preview",
                mutated_project=False,
                operation_id=op_log.operation_id,
            )
            report.structured_errors.append(err_obj.to_dict())
            op_log.record_error(err_obj)
            op_log.record_stage("preview", "invalidated", "Plan fingerprint mismatch")
            report.finished_at = _utc_now()
            report.log_path = op_log.flush(success=False, mutated_project=False)
            return report

        if plan.conflicts:
            report.operation_stage = "preview"
            report.mutated_project = False
            report.install_status = "blocked"
            report.build_status = "not_run"
            for c in plan.conflicts:
                report.errors.append(f"Conflict on '{c.path}': {c.reason} ({c.resolution_hint})")
                err_code = (
                    MODULE_INCOMPATIBLE
                    if "MODULE_INCOMPATIBLE" in c.reason
                    else COMPATIBILITY_UNKNOWN
                    if "COMPATIBILITY_UNKNOWN" in c.reason
                    else CONFLICT_DETECTED
                )
                err_obj = EufiError(
                    code=err_code,
                    category="compatibility"
                    if err_code in {MODULE_INCOMPATIBLE, COMPATIBILITY_UNKNOWN}
                    else "filesystem",
                    severity="error",
                    message=c.reason,
                    details=f"Conflict on '{c.path}' (module: {c.module_id})",
                    suggested_action=c.resolution_hint,
                    recoverable=True,
                    retryable=False,
                    operation_stage="preview",
                    affected_path=c.path,
                    mutated_project=False,
                    operation_id=op_log.operation_id,
                )
                report.structured_errors.append(err_obj.to_dict())
                op_log.record_error(err_obj)
            op_log.record_stage("preview", "blocked", f"{len(plan.conflicts)} blocking conflict(s)")
            report.finished_at = _utc_now()
            report.log_path = op_log.flush(success=False, mutated_project=False)
            return report

        diag = diagnose_project(project)
        if not diag.compatible:
            report.operation_stage = "compatibility"
            report.mutated_project = False
            report.install_status = "blocked"
            report.build_status = "not_run"
            report.errors = [
                f"{item.title}: {item.message}" for item in diag.errors
            ] or ["Project is not compatible with selected ESP32/Arduino modules."]
            err_obj = EufiError(
                code=MODULE_INCOMPATIBLE,
                category="compatibility",
                severity="error",
                message=report.errors[0],
                details="; ".join(report.errors),
                suggested_action="Verifique a plataforma, placa e framework no diagnóstico do projeto.",
                recoverable=False,
                retryable=False,
                operation_stage="compatibility",
                mutated_project=False,
                operation_id=op_log.operation_id,
            )
            report.structured_errors.append(err_obj.to_dict())
            op_log.record_error(err_obj)
            op_log.record_stage("compatibility", "blocked", "Project failed compatibility check")
            report.finished_at = _utc_now()
            report.log_path = op_log.flush(success=False, mutated_project=False)
            return report

        # Mandatory backup before ANY filesystem mutation (PRD §4, §14)
        journal = OperationJournal(root, op_log.operation_id, "install", modules=plan.resolved_modules)
        journal.start(stage="backup")
        report.operation_stage = "backup"
        _progress(22, "Criando backup automático do projeto...")
        backup = create_backup(root, reason="pre-install")
        report.backup_id = backup.backup_id
        journal.advance("write", backup_id=backup.backup_id)
        op_log.record_stage("backup", "ok", f"Created backup {backup.backup_id}")

        try:
            manifests = [self.catalog.get(mid) for mid in plan.resolved_modules]
            state = load_project_state(root)
            state.selected_env = project.selected_env
            now = _utc_now()

            # Write package files
            report.operation_stage = "write"
            total_mods = max(1, len(manifests))
            for idx, m in enumerate(manifests, start=1):
                _progress(
                    28 + int((idx / total_mods) * 28),
                    f"Instalando módulo {m.name} ({idx}/{total_mods})...",
                )
                pkg_dir = Path(m.package_dir)
                mod_files: dict[str, str] = {}
                for fspec in m.files:
                    src = resolve_inside(pkg_dir, fspec.source)
                    dst = resolve_inside(root, fspec.target)
                    data = src.read_bytes()
                    new_hash = sha256_bytes(data)
                    if dst.exists() and sha256_file(dst) == new_hash:
                        report.skipped_files.append(fspec.target)
                    else:
                        existed = dst.exists()
                        report.mutated_project = True
                        atomic_write_bytes(dst, data)
                        if existed:
                            report.updated_files.append(fspec.target)
                        else:
                            report.created_files.append(fspec.target)
                    mod_files[fspec.target] = new_hash

                state.modules[m.id] = InstalledModuleRecord(
                    module_id=m.id,
                    version=m.version,
                    installed_at=now,
                    options=redact_data(plan.options.get(m.id, {})),
                    managed_files=mod_files,
                )

            # Write generated files
            _progress(62, "Gerando fachada EufiFramework e assets do Painel Web...")
            generated = self._compute_generated_files(manifests, plan.options)
            new_gen_hashes: dict[str, str] = {}
            for rel_target, data in generated.items():
                dst = resolve_inside(root, rel_target)
                new_hash = sha256_bytes(data)
                if dst.exists() and sha256_file(dst) == new_hash:
                    report.skipped_files.append(rel_target)
                else:
                    existed = dst.exists()
                    report.mutated_project = True
                    atomic_write_bytes(dst, data)
                    if existed:
                        report.updated_files.append(rel_target)
                    else:
                        report.created_files.append(rel_target)
                new_gen_hashes[rel_target] = new_hash
            state.generated_files = new_gen_hashes
            op_log.record_stage("write", "ok", f"Created {len(report.created_files)}, updated {len(report.updated_files)}")

            # Patch platformio.ini safely
            report.operation_stage = "patch"
            journal.advance("patch", mutated_project=report.mutated_project)
            _progress(74, "Atualizando platformio.ini e integrando src/main.cpp...")
            if project.project_type == "platformio" and project.selected_env:
                ini_path = root / "platformio.ini"
                old_ini = ini_path.read_text(encoding="utf-8", errors="replace")
                use_littlefs = (
                    "eufi-web-dashboard" in plan.resolved_modules
                    and str(plan.options.get("eufi-web-dashboard", {}).get("storage_mode", "progmem")).lower() == "littlefs"
                )
                upgrade_nat_platform = (
                    "eufi-nat-router" in plan.resolved_modules
                    and bool(plan.options.get("eufi-nat-router", {}).get("auto_upgrade_platform", True))
                )
                new_ini = _patch_platformio_ini(
                    old_ini,
                    env_name=project.selected_env,
                    lib_deps=plan.pio_lib_deps_to_add,
                    build_flags=plan.build_flags_to_add,
                    use_littlefs=use_littlefs,
                    upgrade_platform_for_nat=upgrade_nat_platform,
                )
                if new_ini != old_ini:
                    report.mutated_project = True
                    atomic_write_text(ini_path, new_ini, encoding="utf-8")
                    report.patched_files.append("platformio.ini")
                else:
                    report.skipped_files.append("platformio.ini")

            # Non-destructively inject EUFI hooks into user main source (src/main.cpp)
            if project.has_main_source and project.main_source_path:
                main_path = resolve_inside(root, project.main_source_path)
                if main_path.is_file():
                    old_main = main_path.read_text(encoding="utf-8", errors="replace")
                    new_main, src_warnings = inject_eufi_into_source(old_main)
                    for w in src_warnings:
                        if w not in report.warnings:
                            report.warnings.append(w)
                            op_log.record_warning(w)
                    if new_main != old_main:
                        report.mutated_project = True
                        atomic_write_text(main_path, new_main, encoding="utf-8")
                        report.patched_files.append(project.main_source_path)
                    else:
                        report.skipped_files.append(project.main_source_path)
            op_log.record_stage("patch", "ok", f"Patched {len(report.patched_files)} file(s)")

            report.operation_stage = "state"
            journal.advance("state", mutated_project=report.mutated_project)
            save_project_state(root, state)
            report.install_status = "succeeded"
            op_log.record_stage("state", "ok", "Persisted .eufi/state.json")

            # Optional PlatformIO compile test (tracked independently from install_status)
            if run_compile_test:
                report.operation_stage = "build"
                journal.advance("build", mutated_project=report.mutated_project, install_status="succeeded")
                _progress(84, "Executando compilação de teste (pio run)...")
                report.build_test = run_build_test(
                    root,
                    environment=project.selected_env or None,
                    line_cb=log_cb,
                    proc_holder=proc_holder,
                )
                if report.build_test.get("cancelled"):
                    report.build_status = "cancelled"
                elif not report.build_test.get("executed"):
                    report.build_status = "skipped"
                elif report.build_test.get("success"):
                    report.build_status = "succeeded"
                else:
                    report.build_status = "failed"
                    warn_msg = "PlatformIO test build reported errors. Review build_test output or restore backup if needed."
                    report.warnings.append(warn_msg)
                    op_log.record_warning(warn_msg)
                op_log.record_stage(
                    "build",
                    report.build_status,
                    "Compile test finished",
                )
            else:
                report.build_status = "not_run"

            report.success = True
            report.operation_stage = "complete"
            report.finished_at = _utc_now()
            journal.finish(
                "completed",
                stage="complete",
                install_status=report.install_status,
                build_status=report.build_status,
            )
            report.log_path = op_log.flush(
                success=True,
                backup_id=report.backup_id,
                mutated_project=report.mutated_project,
            )
            self._write_operation_log(root, report)
            _progress(100, "Instalação concluída com sucesso!")
            return report

        except Exception as exc:  # noqa: BLE001
            # Automatic rollback on unexpected failure
            err_obj = classify_exception(
                exc,
                operation_stage=report.operation_stage,
                mutated_project=report.mutated_project,
                operation_id=op_log.operation_id,
            )
            report.structured_errors.append(err_obj.to_dict())
            op_log.record_error(err_obj)
            report.errors.append(redact_text(f"Installation failed: {exc}"))
            try:
                restore_backup(root, backup.backup_id)
                report.rolled_back = True
                report.install_status = "rolled_back"
                report.warnings.append(f"Automatic rollback restored backup '{backup.backup_id}'.")
                op_log.record_stage("rollback", "ok", f"Restored backup {backup.backup_id}")
            except Exception as rollback_exc:  # noqa: BLE001
                report.install_status = "failed"
                rb_err = classify_exception(
                    rollback_exc,
                    operation_stage="rollback",
                    mutated_project=report.mutated_project,
                    operation_id=op_log.operation_id,
                )
                report.structured_errors.append(rb_err.to_dict())
                op_log.record_error(rb_err)
                report.errors.append(redact_text(f"Rollback failed: {rollback_exc}"))
            report.success = False
            report.finished_at = _utc_now()
            journal.finish(
                "rolled_back" if report.rolled_back else "failed",
                stage=report.operation_stage,
                install_status=report.install_status,
                build_status=report.build_status,
                error_summary="; ".join(report.errors[:2]),
            )
            report.log_path = op_log.flush(
                success=False,
                backup_id=report.backup_id,
                mutated_project=report.mutated_project,
            )
            return report

    def uninstall(
        self,
        project_path: str | Path,
        module_ids: list[str],
        force_modified: bool = False,
    ) -> OperationReport:
        """Uninstall selected modules without removing user-owned or user-modified files."""
        started_at = _utc_now()
        project = detect_project(project_path)
        root = Path(project.root_path)
        state = load_project_state(root)
        op_log = OperationLogger(root, "uninstall")
        op_log.set_metadata(module_ids=list(module_ids), force_modified=force_modified)

        report = OperationReport(
            operation="uninstall",
            success=False,
            started_at=started_at,
            finished_at=started_at,
            project_root=str(root),
            modules_affected=list(module_ids),
            operation_id=op_log.operation_id,
            diagnostic_id=op_log.diagnostic_id,
            operation_stage="validate",
            mutated_project=False,
            install_status="blocked",
            build_status="not_run",
        )

        installed_ids = set(state.modules.keys())
        target_ids = set(module_ids)
        unknown = target_ids - installed_ids
        if unknown:
            report.errors.append(f"Module(s) not installed: {', '.join(sorted(unknown))}")
            report.finished_at = _utc_now()
            return report

        # Prevent breaking remaining installed modules that depend on targets
        blockers = self.catalog.find_dependents(target_ids, installed_ids)
        if blockers:
            for dependent, needed in blockers.items():
                report.errors.append(
                    f"Cannot uninstall {', '.join(needed)} while '{dependent}' is still installed."
                )
            report.finished_at = _utc_now()
            return report

        # Pre-flight validation of all persisted paths in state.json (prevent tampered state deleting external files)
        path_errors: list[str] = []
        for mid in sorted(target_ids):
            rec_check = state.modules.get(mid)
            if not rec_check:
                continue
            for rel_path in rec_check.managed_files:
                try:
                    resolve_inside(root, rel_path)
                except PathValidationError as exc:
                    path_errors.append(
                        f"Tampered/unsafe path in state.json for '{mid}' ({exc.code}): {exc}"
                    )
        for rel_path in state.generated_files:
            try:
                resolve_inside(root, rel_path)
            except PathValidationError as exc:
                path_errors.append(
                    f"Tampered/unsafe generated path in state.json ({exc.code}): {exc}"
                )
        if path_errors:
            report.errors.extend(path_errors)
            report.finished_at = _utc_now()
            return report

        # Pre-flight lock check before uninstalling
        lock_errors: list[str] = []
        for check_rel in [project.config_file, project.main_source_path]:
            if not check_rel:
                continue
            try:
                check_path = resolve_inside(root, check_rel)
            except PathValidationError as exc:
                lock_errors.append(f"Unsafe project path '{check_rel}': {exc}")
                continue
            if check_path.is_file():
                ok_w, reason_w = check_file_writable(check_path)
                if not ok_w:
                    lock_errors.append(f"Arquivo bloqueado/aberto '{check_rel}': {reason_w}")
        if lock_errors:
            report.errors.extend(lock_errors)
            report.finished_at = _utc_now()
            return report

        journal = OperationJournal(root, op_log.operation_id, "uninstall", modules=list(module_ids))
        journal.start(stage="backup")
        report.operation_stage = "backup"
        backup = create_backup(root, reason="pre-uninstall")
        report.backup_id = backup.backup_id
        journal.advance("uninstall", backup_id=backup.backup_id)
        op_log.record_stage("backup", "ok", f"Created backup {backup.backup_id}")

        try:
            report.operation_stage = "uninstall"
            for mid in sorted(target_ids):
                rec = state.modules.pop(mid)
                for rel_path, expected_hash in rec.managed_files.items():
                    fpath = resolve_inside(root, rel_path)
                    if not fpath.is_file():
                        continue
                    actual_hash = sha256_file(fpath)
                    if actual_hash != expected_hash and not force_modified:
                        report.warnings.append(
                            f"Preserved '{rel_path}' because it was modified by the user."
                        )
                        report.skipped_files.append(rel_path)
                        continue
                    fpath.unlink()
                    report.removed_files.append(rel_path)

            remaining_ids = list(state.modules.keys())
            if not remaining_ids:
                # Remove all generated EUFI files cleanly
                for rel_path, expected_hash in list(state.generated_files.items()):
                    fpath = resolve_inside(root, rel_path)
                    if fpath.is_file():
                        if sha256_file(fpath) == expected_hash or force_modified:
                            fpath.unlink()
                            report.removed_files.append(rel_path)
                        else:
                            report.warnings.append(
                                f"Preserved modified generated file '{rel_path}'."
                            )
                state.generated_files.clear()

                # Clean up empty lib/eufi directory
                eufi_lib = resolve_inside(root, "lib/eufi")
                if eufi_lib.is_dir() and not any(eufi_lib.iterdir()):
                    eufi_lib.rmdir()

                # Remove managed lines from platformio.ini
                ini_path = resolve_inside(root, "platformio.ini")
                if ini_path.is_file():
                    old_ini = ini_path.read_text(encoding="utf-8", errors="replace")
                    new_ini = _strip_eufi_managed_lines(old_ini)
                    if new_ini != old_ini:
                        atomic_write_text(ini_path, new_ini, encoding="utf-8")
                        report.patched_files.append("platformio.ini")

                # Remove only EUFI-managed injected lines from user main source
                if project.has_main_source and project.main_source_path:
                    main_path = resolve_inside(root, project.main_source_path)
                    if main_path.is_file():
                        old_main = main_path.read_text(encoding="utf-8", errors="replace")
                        new_main = strip_eufi_from_source(old_main)
                        if new_main != old_main:
                            main_path.write_text(new_main, encoding="utf-8")
                            report.patched_files.append(project.main_source_path)
            else:
                # Regenerate facade, config, and platformio.ini for remaining modules
                resolved_rem, _ = self.catalog.resolve_dependencies(remaining_ids)
                rem_manifests = [self.catalog.get(mid) for mid in resolved_rem]
                rem_opts = {
                    mid: state.modules[mid].options
                    for mid in resolved_rem
                    if mid in state.modules
                }
                merged_opts = _merge_options(rem_manifests, rem_opts)
                new_generated = self._compute_generated_files(rem_manifests, merged_opts)

                # Remove obsolete generated files (e.g., EufiWebAssets.h when web-dashboard removed)
                for old_rel, old_hash in list(state.generated_files.items()):
                    if old_rel not in new_generated:
                        fpath = resolve_inside(root, old_rel)
                        if fpath.is_file() and (sha256_file(fpath) == old_hash or force_modified):
                            fpath.unlink()
                            report.removed_files.append(old_rel)

                new_gen_hashes: dict[str, str] = {}
                for rel_path, data in new_generated.items():
                    dst = resolve_inside(root, rel_path)
                    atomic_write_bytes(dst, data)
                    new_gen_hashes[rel_path] = sha256_bytes(data)
                    report.updated_files.append(rel_path)
                state.generated_files = new_gen_hashes

                # Re-patch platformio.ini with remaining deps/flags
                ini_path = resolve_inside(root, "platformio.ini")
                if ini_path.is_file() and (state.selected_env or project.selected_env):
                    env_name = state.selected_env or project.selected_env
                    deps: list[str] = []
                    flags: list[str] = []
                    for m in rem_manifests:
                        for d in m.dependencies.pio_lib_deps:
                            if d not in deps:
                                deps.append(d)
                        for f in m.dependencies.build_flags:
                            if f not in flags:
                                flags.append(f)
                    use_lfs = (
                        "eufi-web-dashboard" in resolved_rem
                        and str(merged_opts.get("eufi-web-dashboard", {}).get("storage_mode", "progmem")).lower() == "littlefs"
                    )
                    upgrade_nat_rem = (
                        "eufi-nat-router" in resolved_rem
                        and bool(merged_opts.get("eufi-nat-router", {}).get("auto_upgrade_platform", True))
                    )
                    old_ini = ini_path.read_text(encoding="utf-8", errors="replace")
                    new_ini = _patch_platformio_ini(old_ini, env_name, deps, flags, use_lfs, upgrade_nat_rem)
                    if new_ini != old_ini:
                        atomic_write_text(ini_path, new_ini, encoding="utf-8")
                        report.patched_files.append("platformio.ini")

            # Non-destructively inject EUFI hooks into user main source (src/main.cpp)
            if project.has_main_source and project.main_source_path:
                main_path = resolve_inside(root, project.main_source_path)
                if main_path.is_file():
                    old_main = main_path.read_text(encoding="utf-8", errors="replace")
                    new_main, src_warnings = inject_eufi_into_source(old_main)
                    for w in src_warnings:
                        if w not in report.warnings:
                            report.warnings.append(w)
                    if new_main != old_main:
                        atomic_write_text(main_path, new_main, encoding="utf-8")
                        report.patched_files.append(project.main_source_path)
                    else:
                        report.skipped_files.append(project.main_source_path)

            report.mutated_project = bool(
                report.removed_files or report.updated_files or report.patched_files
            )
            report.operation_stage = "state"
            journal.advance("state", mutated_project=report.mutated_project)
            save_project_state(root, state)
            report.success = True
            report.install_status = "succeeded"
            report.operation_stage = "complete"
            report.finished_at = _utc_now()
            journal.finish("completed", stage="complete", install_status="succeeded", build_status="not_run")
            report.log_path = op_log.flush(
                success=True,
                backup_id=report.backup_id,
                mutated_project=report.mutated_project,
            )
            self._write_operation_log(root, report)
            return report

        except Exception as exc:  # noqa: BLE001
            err_obj = classify_exception(
                exc,
                operation_stage=report.operation_stage,
                mutated_project=report.mutated_project,
                operation_id=op_log.operation_id,
            )
            report.structured_errors.append(err_obj.to_dict())
            op_log.record_error(err_obj)
            report.errors.append(redact_text(f"Uninstall failed: {exc}"))
            try:
                restore_backup(root, backup.backup_id)
                report.rolled_back = True
                report.install_status = "rolled_back"
            except Exception as rb_exc:  # noqa: BLE001
                report.install_status = "failed"
                report.errors.append(redact_text(f"Rollback failed: {rb_exc}"))
            report.success = False
            report.finished_at = _utc_now()
            journal.finish(
                "rolled_back" if report.rolled_back else "failed",
                stage=report.operation_stage,
                install_status=report.install_status,
                build_status="not_run",
                error_summary="; ".join(report.errors[:2]),
            )
            report.log_path = op_log.flush(
                success=False,
                backup_id=report.backup_id,
                mutated_project=report.mutated_project,
            )
            return report

    def _write_operation_log(self, root: Path, report: OperationReport) -> None:
        logs_dir = root / ".eufi" / "reports"
        logs_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        log_path = logs_dir / f"{stamp}_{report.operation}.json"
        sanitized = redact_data(report.to_dict())
        atomic_write_text(log_path, json.dumps(sanitized, indent=2), encoding="utf-8")
