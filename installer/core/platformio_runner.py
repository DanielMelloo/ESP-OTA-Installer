"""PlatformIO CLI discovery and optional build verification runner."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable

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
    timeout_seconds: int = 900,
    line_cb: Callable[[str], None] | None = None,
    proc_holder: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run `pio run` as a post-install verification step, streaming each output line live.

    - line_cb: receives every (redacted) output line in real time.
    - proc_holder: dict where the running Popen is stored under "proc" so callers can cancel it.
    """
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

    def _emit(text: str) -> None:
        if line_cb:
            try:
                line_cb(text)
            except Exception:  # noqa: BLE001
                pass

    try:
        kwargs: dict[str, Any] = {}
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        _emit(f"$ {' '.join(cmd)}")
        proc = subprocess.Popen(
            cmd,
            cwd=str(Path(project_root).resolve()),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=clean_subprocess_env(),
            **kwargs,
        )
        if proc_holder is not None:
            proc_holder["proc"] = proc

        timed_out = {"value": False}

        def _watchdog() -> None:
            try:
                proc.wait(timeout=timeout_seconds)
            except subprocess.TimeoutExpired:
                timed_out["value"] = True
                proc.kill()

        threading.Thread(target=_watchdog, daemon=True).start()

        collected: list[str] = []
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = redact_text(raw.rstrip("\r\n"))
            collected.append(line)
            _emit(line)
        rc = proc.wait()
        if proc_holder is not None:
            proc_holder["proc"] = None

        if timed_out["value"]:
            msg = f"Build timed out after {timeout_seconds}s."
            collected.append(msg)
            _emit(msg)
        cancelled = bool(proc_holder and proc_holder.get("cancelled"))
        if cancelled:
            collected.append("[EUFI] Compilação de teste cancelada pelo usuário.")
            _emit(collected[-1])

        sanitized = "\n".join(collected).strip()
        if len(sanitized) > 8000:
            sanitized = "...[truncated]...\n" + sanitized[-8000:]
        return {
            "executed": True,
            "success": rc == 0 and not timed_out["value"] and not cancelled,
            "returncode": -1 if timed_out["value"] else rc,
            "command": " ".join(cmd),
            "output": sanitized,
            "cancelled": cancelled,
        }
    except OSError as exc:
        return {
            "executed": False,
            "success": False,
            "reason": f"Failed to execute PlatformIO CLI: {exc}",
            "command": " ".join(cmd),
            "output": "",
        }
