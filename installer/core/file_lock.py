"""Pre-flight writability and open/locked file detection (Windows & POSIX)."""

from __future__ import annotations

import ctypes
import os
import stat
from pathlib import Path

# Win32 constants for CreateFileW lock detection
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x80
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_ERROR_ACCESS_DENIED = 5
_ERROR_SHARING_VIOLATION = 32
_ERROR_LOCK_VIOLATION = 33


def check_file_writable(path: str | Path) -> tuple[bool, str]:
    """Verify a target file (or its parent directory if new) can be written right now.

    Detects:
    - Read-only file attributes / missing write permissions
    - Exclusive file locks / open handles held by another process on Windows
    """
    p = Path(path)

    if not p.exists():
        parent = p.parent
        while not parent.exists() and parent != parent.parent:
            parent = parent.parent
        if not parent.exists():
            return False, f"Parent directory does not exist: {parent}"
        if not os.access(parent, os.W_OK):
            return False, f"Directory '{parent}' is not writable."
        return True, ""

    if p.is_dir():
        return False, f"Target path '{p.name}' is a directory, not a file."

    # Check read-only bit first
    try:
        mode = p.stat().st_mode
        if not (mode & stat.S_IWUSR):
            return False, f"File '{p.name}' is marked read-only."
    except OSError as exc:
        return False, f"Cannot stat '{p.name}': {exc}"

    if os.name == "nt":
        # Open with dwShareMode = 0 to detect if another process holds an open handle
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        create_file.restype = ctypes.c_void_p

        handle = create_file(
            str(p),
            _GENERIC_READ | _GENERIC_WRITE,
            0,  # exclusive check: fails with ERROR_SHARING_VIOLATION if open in another app
            None,
            _OPEN_EXISTING,
            _FILE_ATTRIBUTE_NORMAL,
            None,
        )
        if handle == _INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            if err in (_ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION):
                return (
                    False,
                    f"File '{p.name}' is currently open or locked by another application (WinError {err}). Close it before installing.",
                )
            if err == _ERROR_ACCESS_DENIED:
                return (
                    False,
                    f"Write access denied for '{p.name}' (WinError {err}). Check permissions or close apps using it.",
                )
            return False, f"Cannot lock '{p.name}' for writing (WinError {err})."
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return True, ""

    # POSIX fallback
    try:
        with p.open("r+b"):
            pass
        return True, ""
    except OSError as exc:
        return False, f"File '{p.name}' cannot be opened for writing: {exc}"
