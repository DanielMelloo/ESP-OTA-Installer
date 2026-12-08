"""Real ESP32 partition table CSV parser and OTA readiness validator (Phase 2C)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from installer.core.paths import PathValidationError, resolve_inside

_SIZE_RE = re.compile(r"^\s*(0x[0-9a-fA-F]+|\d+)\s*([kKmM]?)\s*$")
_OTA_SUBTYPE_RE = re.compile(r"^ota_(\d+)$", re.IGNORECASE)
_APP_ALIGN = 0x10000
_DATA_ALIGN = 0x1000
_DEFAULT_START_OFFSET = 0x9000

# Built-in Arduino-ESP32 partition tables with real-world OTA metadata.
BUILTIN_PARTITION_TABLES: dict[str, dict[str, Any]] = {
    "default.csv": {"has_otadata": True, "ota_app_slots": 2, "app_partition_kb": 1280, "min_flash_mb": 4},
    "min_spiffs.csv": {"has_otadata": True, "ota_app_slots": 2, "app_partition_kb": 1920, "min_flash_mb": 4},
    "minimal.csv": {"has_otadata": True, "ota_app_slots": 2, "app_partition_kb": 1280, "min_flash_mb": 4},
    "default_ffat.csv": {"has_otadata": True, "ota_app_slots": 2, "app_partition_kb": 1280, "min_flash_mb": 4},
    "default_8mb.csv": {"has_otadata": True, "ota_app_slots": 2, "app_partition_kb": 3200, "min_flash_mb": 8},
    "default_16mb.csv": {"has_otadata": True, "ota_app_slots": 2, "app_partition_kb": 6400, "min_flash_mb": 16},
    "app3m_fat9m_16mb.csv": {"has_otadata": True, "ota_app_slots": 2, "app_partition_kb": 3072, "min_flash_mb": 16},
    "rainmaker.csv": {"has_otadata": True, "ota_app_slots": 2, "app_partition_kb": 1920, "min_flash_mb": 4},
    "huge_app.csv": {"has_otadata": False, "ota_app_slots": 0, "app_partition_kb": 3072, "min_flash_mb": 4},
    "no_ota.csv": {"has_otadata": False, "ota_app_slots": 0, "app_partition_kb": 2048, "min_flash_mb": 4},
    "noota_3g.csv": {"has_otadata": False, "ota_app_slots": 0, "app_partition_kb": 3072, "min_flash_mb": 4},
    "noota_ffat.csv": {"has_otadata": False, "ota_app_slots": 0, "app_partition_kb": 2048, "min_flash_mb": 4},
    "noota_3gffat.csv": {"has_otadata": False, "ota_app_slots": 0, "app_partition_kb": 3072, "min_flash_mb": 4},
    "bare_minimum_2mb.csv": {"has_otadata": False, "ota_app_slots": 0, "app_partition_kb": 1920, "min_flash_mb": 2},
}


@dataclass
class PartitionEntry:
    """Single row parsed from an ESP-IDF / Arduino-ESP32 partition table CSV."""

    name: str
    ptype: str
    subtype: str
    offset: int
    size: int
    flags: str = ""
    line_no: int = 0


@dataclass
class PartitionAnalysis:
    """Structured result of partition table & OTA readiness analysis."""

    status: str  # "compatible" | "incompatible" | "unknown"
    ota_supported: bool | None  # True | False | None (unknown)
    source: str  # "custom_csv" | "builtin_table" | "default_scheme" | "unresolved" | "missing_file" | "invalid_path"
    partition_spec: str = ""
    has_otadata: bool = False
    ota_app_slots: int = 0
    app_partition_kb: int | None = None
    total_required_bytes: int | None = None
    entries: list[PartitionEntry] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    error_code: str = ""


def parse_partition_size(raw: str) -> int:
    """Parse decimal, hex (0x...), K, or M partition size/offset string into bytes."""
    m = _SIZE_RE.match(raw or "")
    if not m:
        raise ValueError(f"Invalid partition size/offset value: '{raw}'")
    num_str, unit = m.group(1), m.group(2).lower()
    base = 16 if num_str.lower().startswith("0x") else 10
    value = int(num_str, base)
    if unit == "k":
        value *= 1024
    elif unit == "m":
        value *= 1024 * 1024
    return value


def _align_up(value: int, alignment: int) -> int:
    return ((value + alignment - 1) // alignment) * alignment


def _normalize_type(raw: str) -> str:
    val = raw.strip().lower()
    if val in {"app", "0", "0x0", "0x00"}:
        return "app"
    if val in {"data", "1", "0x1", "0x01"}:
        return "data"
    if re.match(r"^(0x[0-9a-f]+|\d+)$", val):
        num = int(val, 16 if val.startswith("0x") else 10)
        if 0 <= num <= 0xFE:
            return f"0x{num:02x}"
    raise ValueError(f"Unsupported partition type: '{raw}'")


def parse_partition_csv(text: str) -> tuple[list[PartitionEntry], list[str], str]:
    """Parse and validate an ESP32 partition CSV.

    Returns (entries, issues, error_code).
    """
    entries: list[PartitionEntry] = []
    issues: list[str] = []
    seen_names: set[str] = set()
    next_offset = _DEFAULT_START_OFFSET

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        cols = [c.strip() for c in line.split(",")]
        if len(cols) < 5:
            issues.append(f"Line {line_no}: expected at least 5 CSV columns (Name, Type, SubType, Offset, Size).")
            return [], issues, "OTA_PARTITION_MALFORMED"

        name, raw_type, subtype, raw_offset, raw_size = cols[:5]
        flags = cols[5] if len(cols) > 5 else ""
        if not name:
            issues.append(f"Line {line_no}: partition name cannot be empty.")
            return [], issues, "OTA_PARTITION_MALFORMED"
        if name.lower() in seen_names:
            issues.append(f"Line {line_no}: duplicate partition name '{name}'.")
            return [], issues, "OTA_PARTITION_MALFORMED"
        seen_names.add(name.lower())

        try:
            ptype = _normalize_type(raw_type)
        except ValueError as exc:
            issues.append(f"Line {line_no}: {exc}")
            return [], issues, "OTA_PARTITION_MALFORMED"

        try:
            size = parse_partition_size(raw_size)
        except ValueError as exc:
            issues.append(f"Line {line_no}: {exc}")
            return [], issues, "OTA_PARTITION_MALFORMED"
        if size <= 0:
            issues.append(f"Line {line_no}: partition '{name}' size must be > 0.")
            return [], issues, "OTA_PARTITION_MALFORMED"

        if raw_offset:
            try:
                offset = parse_partition_size(raw_offset)
            except ValueError as exc:
                issues.append(f"Line {line_no}: {exc}")
                return [], issues, "OTA_PARTITION_MALFORMED"
            if offset < 0:
                issues.append(f"Line {line_no}: partition '{name}' offset cannot be negative.")
                return [], issues, "OTA_PARTITION_MALFORMED"
        else:
            align = _APP_ALIGN if ptype == "app" else _DATA_ALIGN
            offset = _align_up(next_offset, align)

        entries.append(
            PartitionEntry(
                name=name,
                ptype=ptype,
                subtype=subtype.strip().lower(),
                offset=offset,
                size=size,
                flags=flags,
                line_no=line_no,
            )
        )
        next_offset = max(next_offset, offset + size)

    if not entries:
        issues.append("Partition CSV contains no partition entries.")
        return [], issues, "OTA_PARTITION_MALFORMED"

    # Check overlapping intervals
    sorted_entries = sorted(entries, key=lambda e: (e.offset, e.offset + e.size))
    for prev, curr in zip(sorted_entries, sorted_entries[1:]):
        prev_end = prev.offset + prev.size
        if curr.offset < prev_end:
            issues.append(
                f"Partition '{curr.name}' (0x{curr.offset:X}) overlaps '{prev.name}' "
                f"(0x{prev.offset:X}..0x{prev_end:X})."
            )
            return entries, issues, "OTA_PARTITION_OVERLAP"

    return entries, [], ""


def analyze_partitions(
    project_root: Path,
    partition_spec: str,
    flash_mb: int | None = None,
) -> PartitionAnalysis:
    """Evaluate real OTA readiness and app partition size from partition CSV or built-in table."""
    spec = (partition_spec or "").strip()

    # 1. Unresolved PlatformIO variable -> UNKNOWN (never guess)
    if "${" in spec:
        return PartitionAnalysis(
            status="unknown",
            ota_supported=None,
            source="unresolved",
            partition_spec=spec,
            issues=[f"Partition setting '{spec}' contains unresolved PlatformIO variable(s)."],
            error_code="OTA_PARTITION_UNKNOWN",
        )

    # 2. Implicit default partition scheme when board_build.partitions is omitted
    if not spec:
        if flash_mb is None:
            return PartitionAnalysis(
                status="unknown",
                ota_supported=None,
                source="default_scheme",
                partition_spec="",
                issues=[
                    "No explicit board_build.partitions and physical flash size is unknown; cannot verify OTA slots."
                ],
                error_code="OTA_PARTITION_UNKNOWN",
            )
        if flash_mb < 4:
            return PartitionAnalysis(
                status="incompatible",
                ota_supported=False,
                source="default_scheme",
                partition_spec="",
                issues=[
                    f"Detected flash size ({flash_mb} MB) is too small for the default dual-OTA partition scheme."
                ],
                error_code="OTA_PARTITION_INCOMPATIBLE",
            )
        default_key = (
            "default_16mb.csv" if flash_mb >= 16 else "default_8mb.csv" if flash_mb >= 8 else "default.csv"
        )
        meta = BUILTIN_PARTITION_TABLES[default_key]
        return PartitionAnalysis(
            status="compatible",
            ota_supported=True,
            source="default_scheme",
            partition_spec=default_key,
            has_otadata=meta["has_otadata"],
            ota_app_slots=meta["ota_app_slots"],
            app_partition_kb=meta["app_partition_kb"],
        )

    # 3. Validate path safety before checking local project filesystem
    try:
        local_csv = resolve_inside(project_root, spec)
    except PathValidationError as exc:
        return PartitionAnalysis(
            status="incompatible",
            ota_supported=False,
            source="invalid_path",
            partition_spec=spec,
            issues=[f"Unsafe partition CSV path '{spec}': {exc}"],
            error_code="OTA_PARTITION_MALFORMED",
        )

    # 4. Local custom CSV takes priority over built-in table name (matches PlatformIO behavior)
    if local_csv.is_file():
        try:
            text = local_csv.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return PartitionAnalysis(
                status="unknown",
                ota_supported=None,
                source="custom_csv",
                partition_spec=spec,
                issues=[f"Failed to read custom partition CSV '{spec}': {exc}"],
                error_code="OTA_PARTITION_UNKNOWN",
            )
        entries, issues, err_code = parse_partition_csv(text)
        if err_code:
            return PartitionAnalysis(
                status="incompatible",
                ota_supported=False,
                source="custom_csv",
                partition_spec=spec,
                entries=entries,
                issues=issues,
                error_code=err_code,
            )

        has_otadata = any(e.ptype == "data" and e.subtype == "ota" for e in entries)
        ota_slots = [e for e in entries if e.ptype == "app" and _OTA_SUBTYPE_RE.match(e.subtype)]
        all_apps = [e for e in entries if e.ptype == "app"]
        app_kb = (
            min(e.size for e in ota_slots) // 1024
            if ota_slots
            else (min(e.size for e in all_apps) // 1024 if all_apps else None)
        )
        total_bytes = max(e.offset + e.size for e in entries)

        ota_issues: list[str] = []
        if flash_mb is not None and total_bytes > flash_mb * 1024 * 1024:
            ota_issues.append(
                f"Partition table '{spec}' requires {total_bytes / (1024 * 1024):.2f} MB, "
                f"exceeding detected flash ({flash_mb} MB)."
            )
        if not has_otadata:
            ota_issues.append(f"Partition table '{spec}' is missing an 'otadata' (type=data, subtype=ota) entry.")
        if len(ota_slots) < 2:
            ota_issues.append(
                f"Partition table '{spec}' defines {len(ota_slots)} OTA app slot(s); at least 2 (ota_0, ota_1) are required."
            )

        if ota_issues:
            return PartitionAnalysis(
                status="incompatible",
                ota_supported=False,
                source="custom_csv",
                partition_spec=spec,
                has_otadata=has_otadata,
                ota_app_slots=len(ota_slots),
                app_partition_kb=app_kb,
                total_required_bytes=total_bytes,
                entries=entries,
                issues=ota_issues,
                error_code="OTA_PARTITION_INCOMPATIBLE",
            )

        return PartitionAnalysis(
            status="compatible",
            ota_supported=True,
            source="custom_csv",
            partition_spec=spec,
            has_otadata=True,
            ota_app_slots=len(ota_slots),
            app_partition_kb=app_kb,
            total_required_bytes=total_bytes,
            entries=entries,
        )

    # 5. Built-in Arduino-ESP32 partition table lookup
    spec_key = spec.lower()
    if spec_key in BUILTIN_PARTITION_TABLES:
        meta = BUILTIN_PARTITION_TABLES[spec_key]
        issues = []
        if flash_mb is not None and flash_mb < meta["min_flash_mb"]:
            issues.append(
                f"Built-in partition table '{spec}' requires at least {meta['min_flash_mb']} MB flash, "
                f"detected {flash_mb} MB."
            )
        if not meta["has_otadata"] or meta["ota_app_slots"] < 2:
            issues.append(
                f"Built-in partition table '{spec}' does not provide otadata + dual OTA app slots."
            )
        if issues:
            return PartitionAnalysis(
                status="incompatible",
                ota_supported=False,
                source="builtin_table",
                partition_spec=spec,
                has_otadata=meta["has_otadata"],
                ota_app_slots=meta["ota_app_slots"],
                app_partition_kb=meta["app_partition_kb"],
                issues=issues,
                error_code="OTA_PARTITION_INCOMPATIBLE",
            )
        return PartitionAnalysis(
            status="compatible",
            ota_supported=True,
            source="builtin_table",
            partition_spec=spec,
            has_otadata=meta["has_otadata"],
            ota_app_slots=meta["ota_app_slots"],
            app_partition_kb=meta["app_partition_kb"],
        )

    # 6. Unknown / missing custom partition CSV -> UNKNOWN (do not claim OTA ready!)
    return PartitionAnalysis(
        status="unknown",
        ota_supported=None,
        source="missing_file",
        partition_spec=spec,
        issues=[
            f"Partition table '{spec}' was not found in the project directory and is not a known built-in table."
        ],
        error_code="OTA_PARTITION_NOT_FOUND",
    )
