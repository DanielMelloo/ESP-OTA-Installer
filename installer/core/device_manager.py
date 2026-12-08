"""Serial device discovery, streaming PlatformIO build/flash runner, and live Serial Monitor."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from installer.core.platformio_runner import find_pio_executable
from installer.core.security_audit import redact_text

ESP_HINT_RE = re.compile(
    r"cp210|ch340|ch341|ch343|ch9102|ftdi|espressif|esp32|jtag|silicon labs|usb.?serial|uart",
    re.IGNORECASE,
)
IPV4_RE = re.compile(r"\b(?:(?:10|172\.(?:1[6-9]|2\d|3[01])|192\.168)\.\d{1,3}\.\d{1,3})\b")
AP_SSID_RE = re.compile(r"\[EUFI\]\[AP\].*?SSID='([^']+)'")


def list_serial_devices() -> list[dict[str, Any]]:
    """List connected serial/COM devices, tagging likely ESP32 USB-UART adapters."""
    devices: list[dict[str, Any]] = []

    try:
        from serial.tools import list_ports  # type: ignore

        for p in sorted(list_ports.comports(), key=lambda x: x.device):
            desc = p.description or ""
            hwid = p.hwid or ""
            mfg = getattr(p, "manufacturer", "") or ""
            combined = f"{desc} {hwid} {mfg}"
            devices.append(
                {
                    "port": p.device,
                    "description": desc,
                    "hwid": hwid,
                    "manufacturer": mfg,
                    "is_likely_esp": bool(ESP_HINT_RE.search(combined)),
                }
            )
        return devices
    except ImportError:
        pass

    # Fallback to `pio device list --json-output` if pyserial is unavailable
    pio = find_pio_executable()
    if not pio:
        return devices
    try:
        proc = subprocess.run(
            [pio, "device", "list", "--json-output"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raw = json.loads(proc.stdout)
            for item in raw:
                desc = str(item.get("description", ""))
                hwid = str(item.get("hwid", ""))
                devices.append(
                    {
                        "port": str(item.get("port", "")),
                        "description": desc,
                        "hwid": hwid,
                        "manufacturer": "",
                        "is_likely_esp": bool(ESP_HINT_RE.search(f"{desc} {hwid}")),
                    }
                )
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return devices


class StreamingPioRunner:
    """Runs PlatformIO compile/upload commands asynchronously with live log streaming."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._running = False
        self._action = ""
        self._command = ""
        self._returncode: int | None = None
        self._lines: deque[tuple[int, str]] = deque(maxlen=2500)
        self._seq = 0

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def _append(self, line: str) -> None:
        clean = redact_text(line.rstrip("\r\n"))
        with self._lock:
            self._seq += 1
            self._lines.append((self._seq, clean))

    def start(
        self,
        action: str,
        project_root: str | Path,
        environment: str | None = None,
        port: str | None = None,
        upload_speed: int | None = None,
    ) -> dict[str, Any]:
        """Start `compile`, `upload`, or `uploadfs` in a background thread."""
        pio = find_pio_executable()
        if not pio:
            return {
                "ok": False,
                "error": "PlatformIO CLI not found. Install PlatformIO Core to compile or flash.",
            }

        with self._lock:
            if self._running:
                return {"ok": False, "error": f"Another PlatformIO operation ({self._action}) is already running."}

        cmd = [pio, "run", "-d", str(Path(project_root).resolve())]
        if environment:
            cmd.extend(["-e", environment])
        if action == "upload":
            cmd.extend(["-t", "upload"])
            if port:
                cmd.extend(["--upload-port", port])
            if upload_speed:
                cmd.extend(["--project-option", f"upload_speed={int(upload_speed)}"])
        elif action == "uploadfs":
            cmd.extend(["-t", "uploadfs"])
            if port:
                cmd.extend(["--upload-port", port])
        elif action != "compile":
            return {"ok": False, "error": f"Unknown PlatformIO action: {action}"}

        with self._lock:
            self._lines.clear()
            self._seq = 0
            self._running = True
            self._action = action
            self._command = " ".join(cmd)
            self._returncode = None

        self._append(f"$ {' '.join(cmd)}")

        def _worker() -> None:
            try:
                env = os.environ.copy()
                env["PYTHONUNBUFFERED"] = "1"
                popen_kwargs: dict[str, Any] = {}
                if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
                    popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env=env,
                    **popen_kwargs,
                )
                with self._lock:
                    self._proc = proc
                assert proc.stdout is not None
                for line in proc.stdout:
                    self._append(line)
                rc = proc.wait()
                with self._lock:
                    self._returncode = rc
                    self._running = False
                    self._proc = None
                self._append(
                    f"[EUFI] {action.upper()} finished with exit code {rc}."
                )
            except Exception as exc:  # noqa: BLE001
                self._append(f"[EUFI] Execution error: {exc}")
                with self._lock:
                    self._returncode = -1
                    self._running = False
                    self._proc = None

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, "action": action, "command": " ".join(cmd)}

    def cancel(self) -> dict[str, Any]:
        with self._lock:
            proc = self._proc
        if proc and proc.poll() is None:
            proc.terminate()
            self._append("[EUFI] Process terminated by user.")
            return {"ok": True}
        return {"ok": False, "error": "No running PlatformIO task."}

    def poll(self, since_seq: int = 0) -> dict[str, Any]:
        with self._lock:
            new_lines = [txt for seq, txt in self._lines if seq > since_seq]
            return {
                "ok": True,
                "running": self._running,
                "action": self._action,
                "command": self._command,
                "returncode": self._returncode,
                "seq": self._seq,
                "lines": new_lines,
            }


class SerialMonitorSession:
    """Thread-safe interactive Serial Monitor for live ESP32 UART logs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._serial: Any = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._port = ""
        self._baudrate = 115200
        self._lines: deque[tuple[int, str]] = deque(maxlen=2000)
        self._seq = 0
        self._detected_ips: list[str] = []
        self._detected_ap_ssid = ""
        self._last_error = ""

    def is_connected(self) -> bool:
        with self._lock:
            return self._serial is not None and bool(getattr(self._serial, "is_open", False))

    def _append(self, line: str) -> None:
        clean = redact_text(line.rstrip("\r\n"))
        with self._lock:
            self._seq += 1
            self._lines.append((self._seq, clean))
            for ip in IPV4_RE.findall(clean):
                if ip not in self._detected_ips:
                    self._detected_ips.append(ip)
            m = AP_SSID_RE.search(clean)
            if m:
                self._detected_ap_ssid = m.group(1)

    def connect(self, port: str, baudrate: int = 115200) -> dict[str, Any]:
        self.disconnect()
        try:
            import serial  # type: ignore
        except ImportError:
            return {
                "ok": False,
                "error": "pyserial is not installed. Run `pip install pyserial`.",
            }

        try:
            ser = serial.Serial()
            ser.port = port
            ser.baudrate = int(baudrate)
            ser.timeout = 0.2
            ser.dtr = False
            ser.rts = False
            ser.open()
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._last_error = str(exc)
            return {"ok": False, "error": f"Failed to open {port}: {exc}"}

        with self._lock:
            self._serial = ser
            self._port = port
            self._baudrate = int(baudrate)
            self._last_error = ""
            self._stop_event.clear()

        self._append(f"[Monitor] Connected to {port} @ {baudrate} baud")

        def _reader() -> None:
            buf = ""
            while not self._stop_event.is_set():
                try:
                    if not ser.is_open:
                        break
                    chunk = ser.read(ser.in_waiting or 1)
                    if not chunk:
                        continue
                    text = chunk.decode("utf-8", errors="replace")
                    buf += text
                    while "\n" in buf:
                        line, buf = buf.split("\n", 1)
                        self._append(line)
                except Exception as exc:  # noqa: BLE001
                    if not self._stop_event.is_set():
                        self._append(f"[Monitor] Disconnected: {exc}")
                        with self._lock:
                            self._last_error = str(exc)
                    break
            try:
                if ser.is_open:
                    ser.close()
            except Exception:  # noqa: BLE001
                pass
            with self._lock:
                if self._serial is ser:
                    self._serial = None

        self._thread = threading.Thread(target=_reader, daemon=True)
        self._thread.start()
        return {"ok": True, "port": port, "baudrate": int(baudrate)}

    def disconnect(self) -> dict[str, Any]:
        self._stop_event.set()
        with self._lock:
            ser = self._serial
            self._serial = None
        if ser is not None:
            try:
                if ser.is_open:
                    ser.close()
            except Exception:  # noqa: BLE001
                pass
            self._append("[Monitor] Disconnected.")
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        return {"ok": True}

    def send(self, text: str, newline: bool = True) -> dict[str, Any]:
        with self._lock:
            ser = self._serial
        if ser is None or not ser.is_open:
            return {"ok": False, "error": "Serial monitor is not connected."}
        try:
            payload = (text + ("\r\n" if newline else "")).encode("utf-8")
            ser.write(payload)
            ser.flush()
            self._append(f"> {text}")
            return {"ok": True}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def reset_esp(self) -> dict[str, Any]:
        """Pulse RTS/EN to reboot ESP32 cleanly into normal app mode."""
        with self._lock:
            ser = self._serial
        if ser is None or not ser.is_open:
            return {"ok": False, "error": "Connect to a serial port first to reset the board."}
        try:
            ser.dtr = False
            ser.rts = True
            time.sleep(0.12)
            ser.rts = False
            self._append("[Monitor] Reset pulse sent (EN/RTS).")
            return {"ok": True}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def clear(self) -> dict[str, Any]:
        with self._lock:
            self._lines.clear()
        return {"ok": True}

    def poll(self, since_seq: int = 0) -> dict[str, Any]:
        with self._lock:
            connected = self._serial is not None and bool(getattr(self._serial, "is_open", False))
            new_lines = [txt for seq, txt in self._lines if seq > since_seq]
            return {
                "ok": True,
                "connected": connected,
                "port": self._port if connected else "",
                "baudrate": self._baudrate,
                "seq": self._seq,
                "lines": new_lines,
                "detected_ips": list(self._detected_ips),
                "detected_ap_ssid": self._detected_ap_ssid,
                "last_error": self._last_error,
            }
