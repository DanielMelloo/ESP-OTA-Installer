"""Project structure, platform, board, and framework detector."""

from __future__ import annotations

import configparser
import json
import re
from pathlib import Path

from installer.models.project import EnvironmentInfo, ProjectInfo
from installer.models.state import ProjectState

ESP32_FAMILY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("esp32s3", re.compile(r"esp32[-_]?s3", re.IGNORECASE)),
    ("esp32s2", re.compile(r"esp32[-_]?s2", re.IGNORECASE)),
    ("esp32c6", re.compile(r"esp32[-_]?c6", re.IGNORECASE)),
    ("esp32c3", re.compile(r"esp32[-_]?c3", re.IGNORECASE)),
    ("esp32h2", re.compile(r"esp32[-_]?h2", re.IGNORECASE)),
    ("esp32", re.compile(r"esp32|m5stack|ttgo|lolin32|featheresp32|heltec|nodemcu-32|wemos_d1_mini32|denky|doit|upesy|az-delivery", re.IGNORECASE)),
    ("esp8266", re.compile(r"esp8266|nodemcuv2|d1_mini|esp12e", re.IGNORECASE)),
]


def _split_pio_list(raw: str) -> list[str]:
    """Split PlatformIO multi-line or comma-separated option values."""
    if not raw:
        return []
    items: list[str] = []
    for line in raw.splitlines():
        cleaned = line.strip()
        if not cleaned or cleaned.startswith(";") or cleaned.startswith("#"):
            continue
        # Remove inline semicolon comments outside quotes
        if " ;" in cleaned:
            cleaned = cleaned.split(" ;", 1)[0].strip()
        if cleaned:
            items.append(cleaned)
    return items


def _infer_board_family(board: str, platform: str) -> str:
    text = f"{board} {platform}".strip()
    for family, regex in ESP32_FAMILY_PATTERNS:
        if regex.search(text):
            return family
    if "espressif32" in platform.lower() or "pioarduino" in platform.lower():
        return "esp32"
    if "espressif8266" in platform.lower():
        return "esp8266"
    return "unknown"


def _parse_platformio_ini(ini_path: Path) -> tuple[list[EnvironmentInfo], str, str, str]:
    """Parse platformio.ini into environments and directory overrides."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str  # preserve case
    content = ini_path.read_text(encoding="utf-8", errors="replace")
    parser.read_string(content)

    src_dir = "src"
    lib_dir = "lib"
    data_dir = "data"
    default_envs: list[str] = []

    if parser.has_section("platformio"):
        src_dir = parser.get("platformio", "src_dir", fallback=src_dir).strip() or "src"
        lib_dir = parser.get("platformio", "lib_dir", fallback=lib_dir).strip() or "lib"
        data_dir = parser.get("platformio", "data_dir", fallback=data_dir).strip() or "data"
        raw_defaults = parser.get("platformio", "default_envs", fallback="")
        default_envs = [
            e.strip() for e in re.split(r"[,\s]+", raw_defaults) if e.strip()
        ]

    # Collect common [env] base options if present
    base_env_opts: dict[str, str] = {}
    if parser.has_section("env"):
        base_env_opts = dict(parser.items("env"))

    environments: list[EnvironmentInfo] = []
    for section in parser.sections():
        if not section.startswith("env:"):
            continue
        env_name = section[4:].strip()
        merged = dict(base_env_opts)
        merged.update(dict(parser.items(section)))

        framework_raw = merged.get("framework", "")
        frameworks = [
            f.strip().lower()
            for f in re.split(r"[,\s]+", framework_raw)
            if f.strip()
        ]

        env = EnvironmentInfo(
            name=env_name,
            platform=merged.get("platform", "").strip(),
            board=merged.get("board", "").strip(),
            framework=frameworks,
            lib_deps=_split_pio_list(merged.get("lib_deps", "")),
            build_flags=_split_pio_list(merged.get("build_flags", "")),
            board_build_partitions=merged.get("board_build.partitions", "").strip(),
            board_build_filesystem=merged.get("board_build.filesystem", "").strip(),
            monitor_speed=merged.get("monitor_speed", "").strip(),
            upload_protocol=merged.get("upload_protocol", "").strip(),
            raw_options=merged,
        )
        environments.append(env)

    # Reorder so default_envs appear first if defined
    if default_envs and environments:
        order = {name: idx for idx, name in enumerate(default_envs)}
        environments.sort(key=lambda e: order.get(e.name, 9999))

    return environments, src_dir, lib_dir, data_dir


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


def detect_project(project_path: str | Path, selected_env: str | None = None) -> ProjectInfo:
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
        environments, src_dir, lib_dir, data_dir = _parse_platformio_ini(ini_path)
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
            board_family=_infer_board_family(detected_board, detected_platform),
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
        src_dir="src",
        lib_dir="lib",
        data_dir="data",
        has_main_source=bool(main_path),
        main_source_path=main_path,
        has_existing_eufi=state is not None and bool(state.modules),
        installed_modules=sorted(state.modules.keys()) if state else [],
        source_files=source_files,
    )
