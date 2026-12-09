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

from installer.core.platformio_runner import clean_subprocess_env, find_pio_executable
from installer.core.security_audit import redact_text

ESP_HINT_RE = re.compile(
    r"cp210|ch340|ch341|ch343|ch9102|ftdi|espressif|esp32|jtag|silicon labs|usb.?serial|uart",
    re.IGNORECASE,
)
IPV4_RE = re.compile(r"\b(?:(?:10|172\.(?:1[6-9]|2\d|3[01])|192\.168)\.\d{1,3}\.\d{1,3})\b")
AP_SSID_RE = re.compile(r"\[EUFI\]\[AP\].*?SSID='([^']+)'")
PCT_RE = re.compile(r"(\d{1,3})\s*%")


def diagnose_hardware_error(raw_text: str, port: str = "") -> dict[str, Any] | None:
    """Translate raw Windows/pyserial/esptool/PlatformIO errors into actionable guidance."""
    text = raw_text or ""
    low = text.lower()
    port_label = port or "COM selecionada"

    if (
        "winerror 31" in low
        or ", 31)" in low
        or "failed to set baud rate" in low
        or "não está funcionando" in low
        or "not functioning" in low
        or "error_gen_failure" in low
    ):
        return {
            "code": "SERIAL_DRIVER_ERR_31",
            "severity": "error",
            "title": f"Falha no driver USB / chip serial na {port_label} (WinError 31)",
            "cause": "O driver USB-Serial do Windows falhou ao configurar a porta (SetCommState / baud rate). Muito comum em placas CH9102/CH343 no Windows 11 por queda de energia USB, hub passivo, cabo instável ou travamento do driver WCH.",
            "steps": [
                "Desplugue o ESP32 da USB, aguarde 3 segundos e reconecte direto em outra porta USB da placa-mãe (evite hubs e teste outro cabo USB de dados).",
                "Clique em 'Atualizar Portas' e tente gravar com Velocidade Upload em 115200.",
                "Se persistir: abra o Gerenciador de Dispositivos -> Portas (COM e LPT) -> Desinstale o dispositivo CH9102/CH343 (marcando remover driver), desplugue a placa, instale o driver oficial WCH CH343SER e reconecte.",
            ],
        }

    if (
        "acesso negado" in low
        or "access is denied" in low
        or "winerror 5" in low
        or ", 5)" in low
        or "resource busy" in low
        or "port is already open" in low
    ):
        return {
            "code": "SERIAL_PORT_BUSY",
            "severity": "error",
            "title": f"Porta {port_label} ocupada por outro programa (Acesso Negado)",
            "cause": "No Windows, apenas um aplicativo pode manter uma porta serial aberta por vez.",
            "steps": [
                "Feche qualquer outro Monitor Serial aberto (Arduino IDE, VS Code / PlatformIO, PuTTY, TeraTerm ou outra instância do EUFI).",
                "Clique em 'Atualizar Portas' e tente conectar ou gravar novamente.",
            ],
        }

    if (
        "filenotfounderror" in low
        or "winerror 2" in low
        or ", 2)" in low
        or "não pode encontrar o arquivo" in low
        or "cannot find the file" in low
        or "could not open port" in low and "no such file" in low
    ):
        return {
            "code": "SERIAL_PORT_NOT_FOUND",
            "severity": "error",
            "title": f"Porta {port_label} desconectada ou inexistente",
            "cause": "O ESP32 foi desconectado, o cabo USB deu mau contato ou o Windows atribuiu outro número de porta COM após o reset.",
            "steps": [
                "Verifique se o cabo USB está firme e é um cabo de dados (não apenas carregamento).",
                "Clique em 'Atualizar Portas' e selecione a nova porta COM detectada.",
            ],
        }

    if (
        "failed to connect to esp" in low
        or "timed out waiting for packet header" in low
        or "wrong boot mode detected" in low
        or "no serial data received" in low
    ):
        return {
            "code": "ESP_BOOTLOADER_TIMEOUT",
            "severity": "warning",
            "title": "ESP32 não entrou em modo Bootloader para gravação",
            "cause": "O circuito de auto-reset (DTR/RTS) não conseguiu colocar o chip em modo de download automaticamente.",
            "steps": [
                "Segure o botão BOOT (ou FLASH) no ESP32.",
                "Dê um toque rápido no botão EN / RST mantendo o BOOT pressionado, depois solte o BOOT.",
                "Clique imediatamente em 'Compilar & Subir pro ESP' (se necessário, mantenha BOOT pressionado até aparecer 'Writing at 0x...').",
                "Desconecte periféricos ligados nos pinos GPIO 0 ou GPIO 12 durante a gravação.",
            ],
        }

    if (
        "invalid head of packet" in low
        or "md5 of file does not match" in low
        or "write timeout" in low
        or "clearcommerror" in low
        or "serial exception" in low
    ):
        return {
            "code": "SERIAL_TRANSFER_INSTABILITY",
            "severity": "warning",
            "title": "Instabilidade ou queda de pacotes na transferência USB",
            "cause": "A comunicação serial perdeu sincronismo durante o envio do firmware.",
            "steps": [
                "Reduza a 'Velocidade Upload' para 115200 no seletor acima.",
                "Use um cabo USB mais curto/de melhor qualidade conectado direto ao computador.",
            ],
        }

    if (
        "this chip is esp32" in low
        or "wrong chip argument" in low
        or "chip stopped responding" in low
    ):
        return {
            "code": "ESP_WRONG_CHIP",
            "severity": "error",
            "title": "Chip ESP conectado diferente da placa configurada no projeto",
            "cause": "O arquivo platformio.ini está configurado para uma família ESP32 diferente do hardware conectado na porta USB.",
            "steps": [
                "Confira o modelo exato gravado no módulo (ESP32, ESP32-S3, ESP32-C3, ESP32-S2).",
                "Ajuste a opção `board = ...` no platformio.ini para corresponder à placa física e recompile.",
            ],
        }

    if (
        "sketch too big" in low
        or "not enough space" in low
        or "exceeds available space" in low
        or "overflowed by" in low
    ):
        return {
            "code": "FLASH_PARTITION_OVERFLOW",
            "severity": "error",
            "title": "Firmware excede o espaço da partição de Flash",
            "cause": "O tamanho do firmware ultrapassou o limite da tabela de partições atual (default.csv permite ~1,25 MB por slot OTA).",
            "steps": [
                "No platformio.ini, configure `board_build.partitions = min_spiffs.csv` (aumenta cada slot OTA para ~1,9 MB).",
                "Se não precisar de todos os módulos, desinstale os não utilizados na aba Catálogo de Módulos.",
            ],
        }

    if "failed to install python dependencies" in low or "no module named 'certifi'" in low:
        return {
            "code": "PIO_PENV_DEPS_ERROR",
            "severity": "error",
            "title": "Falha ao instalar dependências Python no ambiente PlatformIO (penv)",
            "cause": "O ambiente interno do PlatformIO (`~/.platformio/penv`) falhou ao instalar pacotes Python exigidos pela plataforma ESP32.",
            "steps": [
                "Verifique sua conexão com a internet e tente compilar novamente.",
                "Se persistir, repare o penv executando no PowerShell: `& \"$env:USERPROFILE\\.platformio\\penv\\Scripts\\python.exe\" -m pip install --upgrade certifi charset-normalizer requests`.",
                "Como alternativa, desmarque 'Instalar/Atualizar SDK p/ Arduino 3.x (NAT)' ou use uma versão estável anterior do pioarduino.",
            ],
        }

    if "platformio cli not found" in low or "pio" in low and "not recognized" in low:
        return {
            "code": "PIO_CLI_MISSING",
            "severity": "error",
            "title": "PlatformIO CLI não encontrado no sistema",
            "cause": "Não foi possível localizar o executável `pio` no PATH nem na pasta padrão do PlatformIO.",
            "steps": [
                "Instale o PlatformIO Core (`pip install platformio`) ou a extensão PlatformIO IDE no VS Code.",
                "Reinicie o aplicativo após concluir a instalação.",
            ],
        }

    return None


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
        self._port = ""
        self._advice: dict[str, Any] | None = None
        self._progress = 0
        self._stage = "Ocioso"
        self._compile_count = 0
        self._started_at = 0.0
        self._lines: deque[tuple[int, str]] = deque(maxlen=2500)
        self._seq = 0

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def _update_progress_from_line(self, line: str) -> None:
        low = line.lower()
        if "downloading" in low:
            pcts = PCT_RE.findall(line)
            p = int(pcts[-1]) if pcts else 5
            self._progress = max(self._progress, min(40, int(5 + p * 0.35)))
            self._stage = f"Baixando dependências ({p}%)..."
        elif "unpacking" in low:
            pcts = PCT_RE.findall(line)
            p = int(pcts[-1]) if pcts else 10
            self._progress = max(self._progress, min(50, int(35 + p * 0.15)))
            self._stage = f"Descompactando pacotes ({p}%)..."
        elif "scanning dependencies" in low or "dependency graph" in low:
            self._progress = max(self._progress, 18)
            self._stage = "Analisando dependências..."
        elif line.startswith("Compiling "):
            self._compile_count += 1
            est = min(74, 22 + self._compile_count * 2)
            self._progress = max(self._progress, est)
            self._stage = f"Compilando firmware ({self._compile_count} arquivo(s))..."
        elif "archiving " in low:
            self._progress = max(self._progress, 76)
            self._stage = "Empacotando bibliotecas..."
        elif "linking " in low and "firmware.elf" in low:
            self._progress = max(self._progress, 82)
            self._stage = "Linkando firmware.elf..."
        elif "creating esp32 image" in low or "building " in low and "firmware.bin" in low:
            self._progress = max(self._progress, 88 if self._action == "compile" else 65)
            self._stage = "Gerando imagem firmware.bin..."
        elif "connecting.." in low or "uploading " in low:
            self._progress = max(self._progress, 70)
            self._stage = f"Conectando ao ESP32 ({self._port or 'USB'})..."
        elif "writing at 0x" in low:
            pcts = PCT_RE.findall(line)
            if pcts:
                up = min(100, int(pcts[-1]))
                self._progress = max(self._progress, min(98, int(72 + up * 0.26)))
                self._stage = f"Gravando flash no ESP32 ({up}%)..."
        elif "erasing flash" in low:
            self._progress = max(self._progress, 75)
            self._stage = "Apagando toda a flash do ESP32..."
        elif "chip erase completed" in low:
            self._progress = max(self._progress, 96)
            self._stage = "Flash apagada com sucesso!"
        elif "hard resetting" in low or "leaving..." in low:
            self._progress = 99
            self._stage = "Reiniciando ESP32..."

    def _append(self, line: str) -> None:
        clean = redact_text(line.rstrip("\r\n"))
        with self._lock:
            self._seq += 1
            self._lines.append((self._seq, clean))
            self._update_progress_from_line(clean)

    def start(
        self,
        action: str,
        project_root: str | Path,
        environment: str | None = None,
        port: str | None = None,
        upload_speed: int | None = None,
    ) -> dict[str, Any]:
        """Start `compile`, `upload`, `uploadfs`, or `erase` in a background thread."""
        pio = find_pio_executable()
        if not pio:
            msg = "PlatformIO CLI not found. Install PlatformIO Core to compile or flash."
            return {
                "ok": False,
                "error": msg,
                "advice": diagnose_hardware_error(msg),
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
        elif action == "uploadfs":
            cmd.extend(["-t", "uploadfs"])
            if port:
                cmd.extend(["--upload-port", port])
        elif action == "erase":
            cmd.extend(["-t", "erase"])
            if port:
                cmd.extend(["--upload-port", port])
        elif action != "compile":
            return {"ok": False, "error": f"Unknown PlatformIO action: {action}"}

        with self._lock:
            self._lines.clear()
            self._seq = 0
            self._running = True
            self._action = action
            self._port = port or ""
            self._advice = None
            self._progress = 5
            self._compile_count = 0
            self._started_at = time.monotonic()
            self._stage = f"Iniciando {action}..."
            self._command = " ".join(cmd)
            self._returncode = None

        self._append(f"$ {' '.join(cmd)}")

        def _worker() -> None:
            try:
                env = clean_subprocess_env()
                if action == "upload" and upload_speed:
                    env["PLATFORMIO_UPLOAD_SPEED"] = str(int(upload_speed))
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
                    full_log = "\n".join(txt for _, txt in self._lines)
                    self._advice = (
                        diagnose_hardware_error(full_log, port=self._port)
                        if rc != 0
                        else None
                    )
                    self._returncode = rc
                    self._running = False
                    self._proc = None
                    if rc == 0:
                        self._progress = 100
                        self._stage = f"{action.upper()} concluído com sucesso!"
                    else:
                        self._stage = f"{action.upper()} falhou (código {rc})."
                self._append(
                    f"[EUFI] {action.upper()} finished with exit code {rc}."
                )
            except Exception as exc:  # noqa: BLE001
                self._append(f"[EUFI] Execution error: {exc}")
                with self._lock:
                    self._advice = diagnose_hardware_error(str(exc), port=self._port)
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
                "advice": self._advice,
                "progress": self._progress,
                "stage": self._stage,
                "elapsed_sec": int(time.monotonic() - self._started_at) if self._started_at else 0,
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
        self._last_advice: dict[str, Any] | None = None

    def is_connected(self) -> bool:
        with self._lock:
            return self._serial is not None and bool(getattr(self._serial, "is_open", False))

    def _update_progress_from_line(self, line: str) -> None:
        low = line.lower()
        if "downloading" in low:
            pcts = PCT_RE.findall(line)
            p = int(pcts[-1]) if pcts else 5
            self._progress = max(self._progress, min(40, int(5 + p * 0.35)))
            self._stage = f"Baixando dependências ({p}%)..."
        elif "unpacking" in low:
            pcts = PCT_RE.findall(line)
            p = int(pcts[-1]) if pcts else 10
            self._progress = max(self._progress, min(50, int(35 + p * 0.15)))
            self._stage = f"Descompactando pacotes ({p}%)..."
        elif "scanning dependencies" in low or "dependency graph" in low:
            self._progress = max(self._progress, 18)
            self._stage = "Analisando dependências..."
        elif line.startswith("Compiling "):
            self._compile_count += 1
            est = min(74, 22 + self._compile_count * 2)
            self._progress = max(self._progress, est)
            self._stage = f"Compilando firmware ({self._compile_count} arquivo(s))..."
        elif "archiving " in low:
            self._progress = max(self._progress, 76)
            self._stage = "Empacotando bibliotecas..."
        elif "linking " in low and "firmware.elf" in low:
            self._progress = max(self._progress, 82)
            self._stage = "Linkando firmware.elf..."
        elif "creating esp32 image" in low or "building " in low and "firmware.bin" in low:
            self._progress = max(self._progress, 88 if self._action == "compile" else 65)
            self._stage = "Gerando imagem firmware.bin..."
        elif "connecting.." in low or "uploading " in low:
            self._progress = max(self._progress, 70)
            self._stage = f"Conectando ao ESP32 ({self._port or 'USB'})..."
        elif "writing at 0x" in low:
            pcts = PCT_RE.findall(line)
            if pcts:
                up = min(100, int(pcts[-1]))
                self._progress = max(self._progress, min(98, int(72 + up * 0.26)))
                self._stage = f"Gravando flash no ESP32 ({up}%)..."
        elif "erasing flash" in low:
            self._progress = max(self._progress, 75)
            self._stage = "Apagando toda a flash do ESP32..."
        elif "chip erase completed" in low:
            self._progress = max(self._progress, 96)
            self._stage = "Flash apagada com sucesso!"
        elif "hard resetting" in low or "leaving..." in low:
            self._progress = 99
            self._stage = "Reiniciando ESP32..."

    def _append(self, line: str) -> None:
        clean = redact_text(line.rstrip("\r\n"))
        with self._lock:
            self._seq += 1
            self._lines.append((self._seq, clean))
            self._update_progress_from_line(clean)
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
            err_msg = f"Failed to open {port}: {exc}"
            advice = diagnose_hardware_error(err_msg, port=port)
            with self._lock:
                self._last_error = err_msg
                self._last_advice = advice
            return {"ok": False, "error": err_msg, "advice": advice}

        with self._lock:
            self._serial = ser
            self._port = port
            self._baudrate = int(baudrate)
            self._last_error = ""
            self._last_advice = None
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
                        err_msg = f"[Monitor] Disconnected: {exc}"
                        self._append(err_msg)
                        with self._lock:
                            self._last_error = str(exc)
                            self._last_advice = diagnose_hardware_error(str(exc), port=port)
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
                "advice": self._last_advice,
            }
