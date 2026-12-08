"""PlatformIO CLI discovery and optional build verification runner."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from installer.core.security_audit import redact_text


def clean_subprocess_env() -> dict[str, str]:
    """Return an OS environment stripped of PyInstaller variables so child Python tools (pio/pip/uv) stay isolated."""
    env = os.environ.copy()
    for var in (
        "PYTHONHOME",
        "PYTHONPATH",
        "PYTHONEXECUTABLE",
        "PYTHONSTARTUP",
        "TCL_LIBRARY",
        "TK_LIBRARY",
        "_MEIPASS",
        "_MEIPASS2",
    ):
        env.pop(var, None)

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass and "PATH" in env:
        norm_mei = os.path.normcase(os.path.normpath(str(meipass)))
        parts = [
            p
            for p in env["PATH"].split(os.pathsep)
            if p and os.path.normcase(os.path.normpath(p)) != norm_mei
        ]
        env["PATH"] = os.pathsep.join(parts)

    env["PYTHONUNBUFFERED"] = "1"
    return env


def find_pio_executable() -> str | None:
    """Locate the PlatformIO CLI executable on PATH or standard install locations."""
    for candidate in ("pio", "platformio"):
        found = shutil.which(candidate)
        if found:
            return found

    home = Path.home()
    common_paths = [
        home / ".platformio" / "penv" / "Scripts" / "pio.exe",
        home / ".platformio" / "penv" / "Scripts" / "platformio.exe",
        home / ".platformio" / "penv" / "bin" / "pio",
        home / ".platformio" / "penv" / "bin" / "platformio",
    ]
    for path in common_paths:
        if path.is_file():
            return str(path)
    return None


def run_build_test(
    project_root: str | Path,
    environment: str | None = None,
    timeout_seconds: int = 180,
) -> dict[str, Any]:
    """Run `pio run` as a post-install verification step when PlatformIO CLI is installed."""
    pio = find_pio_executable()
    if not pio:
        return {
            "executed": False,
            "success": None,
            "reason": "PlatformIO CLI not installed or not found on PATH.",
            "command": "",
            "output": "",
        }

    cmd = [pio, "run"]
    if environment:
        cmd.extend(["-e", environment])

    try:
        kwargs: dict[str, Any] = {}
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run(
            cmd,
            cwd=str(Path(project_root).resolve()),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            env=clean_subprocess_env(),
            **kwargs,
        )
        combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        sanitized = redact_text(combined).strip()
        # Keep tail if output is huge
        if len(sanitized) > 8000:
            sanitized = "...[truncated]...\n" + sanitized[-8000:]
        return {
            "executed": True,
            "success": proc.returncode == 0,
            "returncode": proc.returncode,
            "command": " ".join(cmd),
            "output": sanitized,
        }
    except subprocess.TimeoutExpired:
        return {
            "executed": True,
            "success": False,
            "returncode": -1,
            "command": " ".join(cmd),
            "output": f"Build timed out after {timeout_seconds}s.",
        }
    except OSError as exc:
        return {
            "executed": False,
            "success": False,
            "reason": f"Failed to execute PlatformIO CLI: {exc}",
            "command": " ".join(cmd),
            "output": "",
        }
