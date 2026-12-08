"""Project structure, platform, board ID, extends/interpolation, and framework detector."""

from __future__ import annotations

import configparser
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from installer.core.partitions import analyze_partitions
from installer.core.platformio_runner import clean_subprocess_env, find_pio_executable
from installer.models.project import EnvironmentInfo, ProjectInfo
from installer.models.state import ProjectState

# Official PlatformIO board ID registry (high-confidence metadata)
KNOWN_BOARDS: dict[str, dict[str, Any]] = {
    # ESP32 classic
    "esp32dev": {"family": "esp32", "flash_mb": 4, "wifi": True, "nvs": True},
    "nodemcu-32s": {"family": "esp32", "flash_mb": 4, "wifi": True, "nvs": True},
    "wemos_d1_mini32": {"family": "esp32", "flash_mb": 4, "wifi": True, "nvs": True},
    "lolin32": {"family": "esp32", "flash_mb": 4, "wifi": True, "nvs": True},
    "lolin32_lite": {"family": "esp32", "flash_mb": 4, "wifi": True, "nvs": True},
    "esp32doit-devkit-v1": {"family": "esp32", "flash_mb": 4, "wifi": True, "nvs": True},
    "az-delivery-devkit-v4": {"family": "esp32", "flash_mb": 4, "wifi": True, "nvs": True},
    "featheresp32": {"family": "esp32", "flash_mb": 4, "wifi": True, "nvs": True},
    "heltec_wifi_lora_32_v2": {"family": "esp32", "flash_mb": 8, "wifi": True, "nvs": True},
    "m5stack-core-esp32": {"family": "esp32", "flash_mb": 16, "wifi": True, "nvs": True},
    # ESP32-S2
    "esp32-s2-saola-1": {"family": "esp32s2", "flash_mb": 4, "wifi": True, "nvs": True},
    "lolin_s2_mini": {"family": "esp32s2", "flash_mb": 4, "wifi": True, "nvs": True},
    "featheresp32-s2": {"family": "esp32s2", "flash_mb": 4, "wifi": True, "nvs": True},
    # ESP32-S3
    "esp32-s3-devkitc-1": {"family": "esp32s3", "flash_mb": 8, "wifi": True, "nvs": True},
    "esp32-s3-devkitm-1": {"family": "esp32s3", "flash_mb": 8, "wifi": True, "nvs": True},
    "lolin_s3": {"family": "esp32s3", "flash_mb": 16, "wifi": True, "nvs": True},
    "lolin_s3_mini": {"family": "esp32s3", "flash_mb": 4, "wifi": True, "nvs": True},
    "seeed_xiao_esp32s3": {"family": "esp32s3", "flash_mb": 8, "wifi": True, "nvs": True},
    # ESP32-C3
    "esp32-c3-devkitm-1": {"family": "esp32c3", "flash_mb": 4, "wifi": True, "nvs": True},
    "esp32-c3-devkitc-02": {"family": "esp32c3", "flash_mb": 4, "wifi": True, "nvs": True},
    "lolin_c3_mini": {"family": "esp32c3", "flash_mb": 4, "wifi": True, "nvs": True},
    "seeed_xiao_esp32c3": {"family": "esp32c3", "flash_mb": 4, "wifi": True, "nvs": True},
    # ESP32-C6 & H2 (recognized accurately, gated per module)
    "esp32-c6-devkitc-1": {"family": "esp32c6", "flash_mb": 4, "wifi": True, "nvs": True},
    "esp32-c6-devkitm-1": {"family": "esp32c6", "flash_mb": 4, "wifi": True, "nvs": True},
    "esp32-h2-devkitm-1": {"family": "esp32h2", "flash_mb": 4, "wifi": False, "nvs": True},
    # ESP8266 (separate limited profile — no NVS, no BLE, no ESP32 APIs)
    "nodemcuv2": {"family": "esp8266", "flash_mb": 4, "wifi": True, "nvs": False},
    "d1_mini": {"family": "esp8266", "flash_mb": 4, "wifi": True, "nvs": False},
    "esp12e": {"family": "esp8266", "flash_mb": 4, "wifi": True, "nvs": False},
    "esp01": {"family": "esp8266", "flash_mb": 1, "wifi": True, "nvs": False},
    "esp01_1m": {"family": "esp8266", "flash_mb": 1, "wifi": True, "nvs": False},
}

# Lower-confidence fallback heuristics matched strictly against the board ID string (NOT platform)
BOARD_NAME_HEURISTICS: list[tuple[str, re.Pattern[str]]] = [
    ("esp32s3", re.compile(r"esp32[-_]?s3", re.IGNORECASE)),
    ("esp32s2", re.compile(r"esp32[-_]?s2", re.IGNORECASE)),
    ("esp32c6", re.compile(r"esp32[-_]?c6", re.IGNORECASE)),
    ("esp32c3", re.compile(r"esp32[-_]?c3", re.IGNORECASE)),
    ("esp32h2", re.compile(r"esp32[-_]?h2", re.IGNORECASE)),
    ("esp32", re.compile(r"esp32", re.IGNORECASE)),
    ("esp8266", re.compile(r"esp8266|esp01|esp12", re.IGNORECASE)),
]

_INTERP_RE = re.compile(r"\$\{([A-Za-z0-9_:\-]+)\.([A-Za-z0-9_.\-]+)\}")
_FLASH_SIZE_RE = re.compile(r"^\s*(\d+)\s*mb?\s*$", re.IGNORECASE)


def _split_pio_list(raw: str) -> list[str]:
    """Split PlatformIO multi-line or comma-separated option values."""
    if not raw:
        return []
    items: list[str] = []
    for line in raw.splitlines():
        cleaned = line.strip()
        if not cleaned or cleaned.startswith(";") or cleaned.startswith("#"):
            continue
        if " ;" in cleaned:
            cleaned = cleaned.split(" ;", 1)[0].strip()
        if cleaned:
            items.append(cleaned)
    return items


def identify_board(board: str) -> tuple[str, str, str, int | None]:
    """Identify chip family, detection source, confidence, and known flash size from board ID.

    Returns (family, source, confidence, flash_mb).
    - Official board ID match -> ("esp32...", "board_id_registry", "high", flash_mb)
    - Name pattern match -> ("esp32...", "name_heuristic", "low", None)
    - Unknown -> ("unknown", "unresolved", "none", None)
    """
    board_key = board.strip().lower()
    if not board_key:
        return ("unknown", "unresolved", "none", None)

    if board_key in KNOWN_BOARDS:
        meta = KNOWN_BOARDS[board_key]
        return (meta["family"], "board_id_registry", "high", meta.get("flash_mb"))

    for family, regex in BOARD_NAME_HEURISTICS:
        if regex.search(board_key):
            return (family, "name_heuristic", "low", None)

    return ("unknown", "unresolved", "none", None)


def _resolve_section_options(
    parser: configparser.ConfigParser,
    section: str,
    visiting: set[str] | None = None,
) -> dict[str, str]:
    """Resolve a section including recursive `extends = a, b` inheritance with cycle protection."""
    visiting = visiting or set()
    if section in visiting or not parser.has_section(section):
        return {}
    visiting.add(section)

    merged: dict[str, str] = {}
    raw_items = dict(parser.items(section))
    extends_raw = raw_items.get("extends", "")
    if extends_raw:
        parents = [p.strip() for p in re.split(r"[,\s]+", extends_raw) if p.strip()]
        for parent in parents:
            merged.update(_resolve_section_options(parser, parent, set(visiting)))

    for k, v in raw_items.items():
        if k == "extends":
            continue
        merged[k] = v
    return merged


def _interpolate_options(
    parser: configparser.ConfigParser,
    section: str,
    options: dict[str, str],
) -> tuple[dict[str, str], list[str]]:
    """Expand `${section.option}` and `${this.option}` references; return unresolved refs."""
    resolved = dict(options)
    unresolved: list[str] = []

    for _ in range(5):  # bounded multi-pass expansion
        changed = False
        for k, v in list(resolved.items()):
            if "${" not in v:
                continue

            def _repl(match: re.Match[str]) -> str:
                nonlocal changed
                ref_sec, ref_opt = match.group(1), match.group(2)
                if ref_sec == "this":
                    if ref_opt in resolved:
                        changed = True
                        return resolved[ref_opt]
                elif ref_sec == "sysenv":
                    env_val = os.environ.get(ref_opt)
                    if env_val is not None:
                        changed = True
                        return env_val
                elif parser.has_section(ref_sec):
                    sec_opts = _resolve_section_options(parser, ref_sec)
                    if ref_opt in sec_opts:
                        changed = True
                        return sec_opts[ref_opt]
                return match.group(0)

            resolved[k] = _INTERP_RE.sub(_repl, v)
        if not changed:
            break

    for k, v in resolved.items():
        for m in _INTERP_RE.finditer(v):
            unresolved.append(f"{section}.{k}: {m.group(0)}")
    return resolved, unresolved


def _run_pio_project_config(root: Path, timeout_seconds: int = 8) -> dict[str, dict[str, Any]] | None:
    """Invoke `pio project config --json-output` with strict timeout as fallback for complex configs."""
    pio = find_pio_executable()
    if not pio:
        return None
    try:
        kwargs: dict[str, Any] = {}
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run(
            [pio, "project", "config", "--json-output"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            env=clean_subprocess_env(),
            **kwargs,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        parsed = json.loads(proc.stdout)
        # pio project config --json-output returns [[section_name, [[key, value], ...]], ...]
        if isinstance(parsed, list):
            sections: dict[str, dict[str, Any]] = {}
            for entry in parsed:
                if isinstance(entry, list) and len(entry) == 2:
                    sec_name, kv_list = entry
                    sec_dict: dict[str, Any] = {}
                    for kv in kv_list:
                        if isinstance(kv, list) and len(kv) == 2:
                            sec_dict[str(kv[0])] = kv[1]
                    sections[str(sec_name)] = sec_dict
            return sections
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def _to_str_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    return _split_pio_list(str(val or ""))


def _parse_platformio_ini(
    ini_path: Path, *, allow_pio_config: bool = True
) -> tuple[list[EnvironmentInfo], str, str, str, str, list[str]]:
    """Parse platformio.ini with [env], extends, and variable interpolation (+ optional pio CLI fallback)."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    content = ini_path.read_text(encoding="utf-8", errors="replace")
    parser.read_string(content)

    src_dir = "src"
    lib_dir = "lib"
    data_dir = "data"
    default_envs: list[str] = []
    extra_configs = False

    if parser.has_section("platformio"):
        src_dir = parser.get("platformio", "src_dir", fallback=src_dir).strip() or "src"
        lib_dir = parser.get("platformio", "lib_dir", fallback=lib_dir).strip() or "lib"
        data_dir = parser.get("platformio", "data_dir", fallback=data_dir).strip() or "data"
        raw_defaults = parser.get("platformio", "default_envs", fallback="")
        default_envs = [
            e.strip() for e in re.split(r"[,\s]+", raw_defaults) if e.strip()
        ]
        extra_configs = bool(parser.get("platformio", "extra_configs", fallback="").strip())

    base_env_opts = _resolve_section_options(parser, "env") if parser.has_section("env") else {}

    all_unresolved: list[str] = []
    raw_envs: dict[str, dict[str, str]] = {}
    for section in parser.sections():
        if not section.startswith("env:"):
            continue
        env_name = section[4:].strip()
        merged = dict(base_env_opts)
        merged.update(_resolve_section_options(parser, section))
        interpolated, unres = _interpolate_options(parser, section, merged)
        all_unresolved.extend(unres)
        raw_envs[env_name] = interpolated

    config_resolution = "complete"
    config_warnings: list[str] = []

    if (all_unresolved or extra_configs) and allow_pio_config:
        pio_cfg = _run_pio_project_config(ini_path.parent)
        if pio_cfg:
            config_resolution = "pio_cli"
            for sec_name, sec_opts in pio_cfg.items():
                if not sec_name.startswith("env:"):
                    continue
                ename = sec_name[4:].strip()
                flat = {
                    k: ("\n".join(str(x) for x in v) if isinstance(v, list) else str(v))
                    for k, v in sec_opts.items()
                }
                raw_envs[ename] = flat
        else:
            config_resolution = "partial"
            if extra_configs:
                config_warnings.append(
                    "platformio.ini references extra_configs, but PlatformIO CLI could not resolve them."
                )
            if all_unresolved:
                config_warnings.append(
                    f"Unresolved PlatformIO variable(s): {', '.join(all_unresolved[:5])}."
                )
    elif all_unresolved or extra_configs:
        config_resolution = "partial"
        if all_unresolved:
            config_warnings.append(
                f"Unresolved PlatformIO variable(s): {', '.join(all_unresolved[:5])}."
            )

    environments: list[EnvironmentInfo] = []
    for env_name, merged in raw_envs.items():
        framework_raw = merged.get("framework", "")
        frameworks = [
            f.strip().lower()
            for f in re.split(r"[,\s]+", framework_raw)
            if f.strip()
        ]
        environments.append(
            EnvironmentInfo(
                name=env_name,
                platform=merged.get("platform", "").strip(),
                board=merged.get("board", "").strip(),
                framework=frameworks,
                lib_deps=_to_str_list(merged.get("lib_deps", "")),
                build_flags=_to_str_list(merged.get("build_flags", "")),
                board_build_partitions=merged.get("board_build.partitions", "").strip(),
                board_build_filesystem=merged.get("board_build.filesystem", "").strip(),
                monitor_speed=merged.get("monitor_speed", "").strip(),
                upload_protocol=merged.get("upload_protocol", "").strip(),
                raw_options=merged,
            )
        )

    if default_envs and environments:
        order = {name: idx for idx, name in enumerate(default_envs)}
        environments.sort(key=lambda e: order.get(e.name, 9999))

    return environments, src_dir, lib_dir, data_dir, config_resolution, config_warnings


def _collect_source_files(root: Path, src_dir: str) -> tuple[list[str], str]:
    """List user source files and find main entry file if present."""
    src_root = root / src_dir
    source_files: list[str] = []
    main_path = ""
    exts = {".cpp", ".c", ".ino", ".h", ".hpp"}

    search_roots = [src_root] if src_root.is_dir() else [root]
    for sroot in search_roots:
        for path in sorted(sroot.rglob("*")):
            if not path.is_file():
                continue
            rel_parts = path.relative_to(root).parts
            if any(p.startswith(".") or p in {".pio", "lib", "build"} for p in rel_parts):
                continue
            if path.suffix.lower() in exts:
                rel_str = path.relative_to(root).as_posix()
                source_files.append(rel_str)
                if path.name.lower() in {"main.cpp", "main.c"} or path.suffix.lower() == ".ino":
                    if not main_path:
                        main_path = rel_str
    return source_files, main_path


def _infer_installed_from_lib(root: Path) -> list[str]:
    """Fallback detection of EUFI modules in lib/eufi/ when .eufi/state.json is absent (e.g. git clone)."""
    eufi_lib = root / "lib" / "eufi"
    if not eufi_lib.is_dir():
        return []

    header_map = {
        "EufiCore.h": "eufi-core",
        "EufiDeviceSettings.h": "eufi-device-settings",
        "EufiSecurity.h": "eufi-security",
        "EufiWifiManager.h": "eufi-wifi",
        "EufiApManager.h": "eufi-ap",
        "EufiWebDashboard.h": "eufi-web-dashboard",
        "EufiOtaManager.h": "eufi-ota",
        "EufiNatRouter.h": "eufi-nat-router",
    }
    found = [mid for hdr, mid in header_map.items() if (eufi_lib / hdr).is_file()]
    return sorted(found)


def _load_eufi_state(root: Path) -> ProjectState | None:
    state_file = root / ".eufi" / "state.json"
    if not state_file.is_file():
        return None
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        return ProjectState.from_dict(data)
    except (OSError, ValueError, KeyError):
        return None


def _extract_env_flash_mb(env: EnvironmentInfo | None, registry_flash: int | None) -> int | None:
    if env is not None:
        raw_fs = env.raw_options.get("board_upload.flash_size", "") or env.raw_options.get(
            "board_build.flash_size", ""
        )
        m = _FLASH_SIZE_RE.match(raw_fs)
        if m:
            return int(m.group(1))
    return registry_flash


def detect_project(
    project_path: str | Path,
    selected_env: str | None = None,
    *,
    allow_pio_config: bool = True,
) -> ProjectInfo:
    """Inspect a directory and identify PlatformIO or Arduino project metadata."""
    root = Path(project_path).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise FileNotFoundError(f"Project directory not found: {root}")

    ini_path = root / "platformio.ini"
    ino_files = sorted(root.glob("*.ino"))
    state = _load_eufi_state(root)
    installed_modules = sorted(
        set(state.modules.keys() if state else []) | set(_infer_installed_from_lib(root))
    )

    if ini_path.is_file():
        (
            environments,
            src_dir,
            lib_dir,
            data_dir,
            config_resolution,
            config_warnings,
        ) = _parse_platformio_ini(ini_path, allow_pio_config=allow_pio_config)

        chosen: EnvironmentInfo | None = None
        if selected_env:
            for env in environments:
                if env.name == selected_env:
                    chosen = env
                    break
        if chosen is None and state and state.selected_env:
            for env in environments:
                if env.name == state.selected_env:
                    chosen = env
                    break
        if chosen is None and environments:
            chosen = environments[0]

        source_files, main_path = _collect_source_files(root, src_dir)
        detected_board = chosen.board if chosen else ""
        detected_platform = chosen.platform if chosen else ""
        detected_framework = ", ".join(chosen.framework) if chosen and chosen.framework else ""

        family, det_source, det_conf, reg_flash = identify_board(detected_board)
        flash_mb = _extract_env_flash_mb(chosen, reg_flash)
        app_partition_kb: int | None = None
        if chosen is not None and family != "esp8266":
            part_info = analyze_partitions(root, chosen.board_build_partitions, flash_mb=flash_mb)
            app_partition_kb = part_info.app_partition_kb

        return ProjectInfo(
            root_path=str(root),
            name=root.name,
            project_type="platformio",
            config_file="platformio.ini",
            environments=environments,
            selected_env=chosen.name if chosen else "",
            detected_board=detected_board,
            detected_platform=detected_platform,
            detected_framework=detected_framework,
            board_family=family,
            board_detection_source=det_source,
            board_detection_confidence=det_conf,
            config_resolution=config_resolution,
            config_warnings=config_warnings,
            detected_flash_mb=flash_mb,
            detected_app_partition_kb=app_partition_kb,
            src_dir=src_dir,
            lib_dir=lib_dir,
            data_dir=data_dir,
            has_main_source=bool(main_path),
            main_source_path=main_path,
            has_existing_eufi=bool(installed_modules),
            installed_modules=installed_modules,
            source_files=source_files,
        )

    if ino_files:
        source_files, main_path = _collect_source_files(root, ".")
        return ProjectInfo(
            root_path=str(root),
            name=root.name,
            project_type="arduino",
            config_file=ino_files[0].name,
            environments=[],
            selected_env="",
            detected_board="unknown (Arduino IDE sketch)",
            detected_platform="arduino",
            detected_framework="arduino",
            board_family="unknown",
            board_detection_source="unresolved",
            board_detection_confidence="none",
            src_dir=".",
            lib_dir="libraries",
            data_dir="data",
            has_main_source=True,
            main_source_path=ino_files[0].name,
            has_existing_eufi=bool(installed_modules),
            installed_modules=installed_modules,
            source_files=source_files,
        )

    source_files, main_path = _collect_source_files(root, "src")
    return ProjectInfo(
        root_path=str(root),
        name=root.name,
        project_type="unknown",
        config_file="",
        environments=[],
        selected_env="",
        detected_board="",
        detected_platform="",
        detected_framework="",
        board_family="unknown",
        board_detection_source="unresolved",
        board_detection_confidence="none",
        src_dir="src",
        lib_dir="lib",
        data_dir="data",
        has_main_source=bool(main_path),
        main_source_path=main_path,
        has_existing_eufi=bool(installed_modules),
        installed_modules=installed_modules,
        source_files=source_files,
    )
