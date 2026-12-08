"""Resource path resolution and strict root-confined path validation (Windows & POSIX)."""

from __future__ import annotations

import re
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class PathValidationError(ValueError):
    """Raised when a relative path attempts traversal, escape, or invalid syntax."""

    def __init__(self, message: str, *, raw_path: str = "", base_dir: str = "") -> None:
        super().__init__(message)
        self.code = "PATH_OUTSIDE_ROOT"
        self.raw_path = raw_path
        self.base_dir = base_dir


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller executable."""
    return bool(getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"))


def bundle_root() -> Path:
    """Return the root directory containing read-only bundled assets (packages/, web/)."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS")).resolve()
    return Path(__file__).resolve().parents[2]


def runtime_dir() -> Path:
    """Return the directory where the executable (or repo root in dev) resides."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def resource_path(*parts: str) -> Path:
    """Resolve a bundled resource path relative to the bundle root."""
    return bundle_root().joinpath(*parts)


def validate_relative_path(relative_path: str | Path, *, allow_root: bool = False) -> tuple[str, ...]:
    """Validate and split a relative path, rejecting traversal, absolute, drive, and UNC paths.

    Returns normalized non-empty path segments (preserving Unicode, spaces, and accents).
    """
    raw = str(relative_path) if relative_path is not None else ""
    if not raw or not raw.strip():
        raise PathValidationError("Path must not be empty.", raw_path=raw)
    if "\x00" in raw:
        raise PathValidationError("Path contains null byte.", raw_path=raw)

    # Reject UNC paths (\\server\share or //server/share) and leading slash/backslash
    if raw.startswith(("\\\\", "//", "/", "\\")):
        raise PathValidationError(
            f"Absolute or UNC path is not allowed: '{raw}'", raw_path=raw
        )

    # Reject Windows drive letters (C:\..., C:/..., C:relative) on ALL platforms
    if _WINDOWS_DRIVE_RE.match(raw):
        raise PathValidationError(
            f"Windows drive path is not allowed: '{raw}'", raw_path=raw
        )

    # Extra check via PureWindowsPath / PurePosixPath
    if PureWindowsPath(raw).is_absolute() or PurePosixPath(raw).is_absolute():
        raise PathValidationError(f"Absolute path is not allowed: '{raw}'", raw_path=raw)

    # Normalize mixed separators into forward-slash segments
    normalized = raw.replace("\\", "/")
    raw_segments = normalized.split("/")
    parts: list[str] = []
    for seg in raw_segments:
        if seg == "" or seg == ".":
            continue
        if seg == "..":
            raise PathValidationError(
                f"Path traversal ('..') is not allowed: '{raw}'", raw_path=raw
            )
        if _WINDOWS_DRIVE_RE.match(seg):
            raise PathValidationError(
                f"Drive specifier inside path is not allowed: '{raw}'", raw_path=raw
            )
        parts.append(seg)

    if not parts and not allow_root:
        raise PathValidationError(
            f"Path resolves to root directory without a file/subpath: '{raw}'", raw_path=raw
        )

    return tuple(parts)


def resolve_inside(
    base: str | Path,
    relative_path: str | Path,
    *,
    allow_root: bool = False,
) -> Path:
    """Resolve `relative_path` strictly inside `base`, rejecting escapes and external symlinks.

    - Rejects empty paths, null bytes, '..', POSIX/Windows absolute paths, drive paths, and UNC paths.
    - Checks every existing intermediate component and the final path for symlinks pointing outside `base`.
    - Confirms ancestry using `Path.is_relative_to()` (never string prefix matching).
    """
    base_resolved = Path(base).expanduser().resolve()
    parts = validate_relative_path(relative_path, allow_root=allow_root)

    if not parts:
        return base_resolved

    # Walk each component to catch symlinks (including dangling symlinks) escaping base_resolved
    cursor = base_resolved
    for part in parts:
        cursor = cursor / part
        if cursor.is_symlink():
            try:
                link_target = cursor.resolve(strict=False)
            except OSError as exc:
                raise PathValidationError(
                    f"Cannot resolve symlink '{relative_path}': {exc}",
                    raw_path=str(relative_path),
                    base_dir=str(base_resolved),
                ) from exc
            if not link_target.is_relative_to(base_resolved):
                raise PathValidationError(
                    f"Symlink '{relative_path}' points outside authorized root '{base_resolved}'.",
                    raw_path=str(relative_path),
                    base_dir=str(base_resolved),
                )

    resolved = cursor.resolve(strict=False)
    if not resolved.is_relative_to(base_resolved):
        raise PathValidationError(
            f"Resolved path '{relative_path}' escapes authorized root '{base_resolved}'.",
            raw_path=str(relative_path),
            base_dir=str(base_resolved),
        )
    if not allow_root and resolved == base_resolved:
        raise PathValidationError(
            f"Path '{relative_path}' resolves to root directory itself.",
            raw_path=str(relative_path),
            base_dir=str(base_resolved),
        )

    return resolved
