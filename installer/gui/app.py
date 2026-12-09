"""PyWebView desktop application and Python <-> JavaScript bridge."""

from __future__ import annotations

import subprocess
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any

from installer import __app_name__, __version__
from installer.core.backup import delete_backup, list_backups, prune_backups, restore_backup
from installer.core.catalog import ModuleCatalog
from installer.core.detector import detect_project
from installer.core.device_manager import (
    SerialMonitorSession,
    StreamingPioRunner,
    list_serial_devices,
)
from installer.core.diagnostics import diagnose_project
from installer.core.doctor import run_doctor
from installer.core.engine import InstallerEngine, load_project_state
from installer.core.journal import find_incomplete_operations, mark_operation_resolved
from installer.core.operation_logger import list_operation_logs
from installer.core.paths import resource_path, runtime_dir
from installer.models.errors import classify_exception


class DesktopApi:
    """Exposed to the PyWebView frontend via window.pywebview.api."""

    def __init__(self, initial_project: str | None = None) -> None:
        self.catalog = ModuleCatalog()
        self.engine = InstallerEngine(catalog=self.catalog)
        self.pio_runner = StreamingPioRunner()
        self.serial_monitor = SerialMonitorSession()
        self.initial_project = initial_project or ""
        self._window: Any = None
        self._install_lock = threading.Lock()
        self._install_log: list[tuple[int, str]] = []
        self._install_log_seq = 0
        self._install_proc_holder: dict[str, Any] = {}
        self._install_state: dict[str, Any] = {
            "running": False,
            "progress": 0,
            "stage": "",
            "done": False,
            "result": None,
            "error": "",
        }

    def attach_window(self, window: Any) -> None:
        self._window = window

    def shutdown(self) -> None:
        self.serial_monitor.disconnect()
        if self.pio_runner.is_running():
            self.pio_runner.cancel()

    @staticmethod
    def _error_response(exc: Exception, *, stage: str = "") -> dict[str, Any]:
        err = classify_exception(exc, operation_stage=stage)
        return {
            "ok": False,
            "error": err.message,
            "error_info": err.to_dict(),
            "operation_id": err.operation_id,
            "diagnostic_id": err.diagnostic_id,
        }

    def get_app_meta(self) -> dict[str, Any]:
        candidates = [
            runtime_dir() / "sandbox" / "esp32-test-project",
            Path.cwd() / "sandbox" / "esp32-test-project",
            runtime_dir() / "examples" / "esp32-pio-sample",
            Path.cwd() / "examples" / "esp32-pio-sample",
        ]
        chosen = next((p for p in candidates if p.is_dir()), None)
        return {
            "app_name": __app_name__,
            "version": __version__,
            "initial_project": self.initial_project,
            "sample_project": str(chosen) if chosen else "",
        }

    def select_project_folder(self) -> dict[str, Any]:
        if self._window is None:
            return {"ok": False, "path": "", "error": "Desktop window not attached."}
        import webview  # type: ignore

        folder_mode = getattr(webview, "FileDialog", None)
        dialog_type = folder_mode.FOLDER if folder_mode else webview.FOLDER_DIALOG
        selected = self._window.create_file_dialog(dialog_type)
        if not selected:
            return {"ok": False, "path": ""}
        chosen = selected[0] if isinstance(selected, (list, tuple)) else str(selected)
        return {"ok": True, "path": str(chosen)}

    def list_catalog(self) -> dict[str, Any]:
        self.catalog.reload()
        return {
            "ok": True,
            "modules": [m.to_dict() for m in self.catalog.list_modules()],
        }

    def analyze_project(self, project_path: str, env_name: str | None = None) -> dict[str, Any]:
        try:
            self.catalog.reload()
            project = detect_project(project_path, selected_env=env_name or None)
            diagnostics = diagnose_project(project)
            state = load_project_state(project.root_path)
            backups = list_backups(project.root_path)

            installed_set = set(project.installed_modules) | set(state.modules.keys())
            modules_out: list[dict[str, Any]] = []
            for m in self.catalog.list_modules():
                mod_compat = self.catalog.evaluate_compatibility(
                    m, project, capabilities=diagnostics.capabilities
                )
                entry = m.to_dict()
                entry["compatible"] = mod_compat.is_compatible
                entry["compatibility_status"] = mod_compat.status
                entry["compatibility_reasons"] = list(mod_compat.reasons)
                entry["missing_capabilities"] = list(mod_compat.missing_capabilities)
                entry["unknown_factors"] = list(mod_compat.unknown_factors)
                entry["installed"] = m.id in installed_set
                entry["installed_version"] = (
                    state.modules[m.id].version
                    if m.id in state.modules
                    else ("detectado em lib/eufi" if m.id in installed_set else "")
                )
                entry["saved_options"] = (
                    state.modules[m.id].options if m.id in state.modules else {}
                )
                modules_out.append(entry)

            return {
                "ok": True,
                "project": project.to_dict(),
                "diagnostics": diagnostics.to_dict(),
                "modules": modules_out,
                "backups": [b.to_dict() for b in backups],
                "state": state.to_dict(),
                "incomplete_operations": [op.to_dict() for op in find_incomplete_operations(project.root_path)],
            }
        except Exception as exc:  # noqa: BLE001
            return self._error_response(exc, stage="analyze")

    def preview_install(
        self,
        project_path: str,
        selected_modules: list[str],
        options: dict[str, dict[str, Any]] | None = None,
        env_name: str | None = None,
        overwrite_conflicts: bool = False,
    ) -> dict[str, Any]:
        try:
            plan = self.engine.preview_install(
                project_path=project_path,
                selected_modules=selected_modules,
                options=options,
                selected_env=env_name or None,
                overwrite_conflicts=overwrite_conflicts,
            )
            return {"ok": True, "plan": plan.to_dict()}
        except Exception as exc:  # noqa: BLE001
            return self._error_response(exc, stage="preview")

    def run_install(
        self,
        project_path: str,
        selected_modules: list[str],
        options: dict[str, dict[str, Any]] | None = None,
        env_name: str | None = None,
        overwrite_conflicts: bool = False,
        run_compile_test: bool = False,
        expected_plan_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        try:
            report = self.engine.install(
                project_path=project_path,
                selected_modules=selected_modules,
                options=options,
                selected_env=env_name or None,
                overwrite_conflicts=overwrite_conflicts,
                expected_plan_fingerprint=expected_plan_fingerprint or None,
                run_compile_test=run_compile_test,
            )
            return {"ok": True, "report": report.to_dict()}
        except Exception as exc:  # noqa: BLE001
            return self._error_response(exc, stage="install")

    def run_uninstall(
        self,
        project_path: str,
        module_ids: list[str],
        force_modified: bool = False,
    ) -> dict[str, Any]:
        try:
            report = self.engine.uninstall(
                project_path=project_path,
                module_ids=module_ids,
                force_modified=force_modified,
            )
            return {"ok": True, "report": report.to_dict()}
        except Exception as exc:  # noqa: BLE001
            return self._error_response(exc, stage="uninstall")

    def start_install_async(
        self,
        project_path: str,
        selected_modules: list[str],
        options: dict[str, dict[str, Any]] | None = None,
        env_name: str | None = None,
        overwrite_conflicts: bool = False,
        run_compile_test: bool = False,
        expected_plan_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        with self._install_lock:
            if self._install_state["running"]:
                return {"ok": False, "error": "Já existe uma instalação em andamento."}
            self._install_state = {
                "running": True,
                "progress": 5,
                "stage": "Iniciando instalação...",
                "done": False,
                "result": None,
                "error": "",
            }
            self._install_log = []
            self._install_log_seq = 0
            self._install_proc_holder = {}

        def _log(line: str) -> None:
            with self._install_lock:
                self._install_log_seq += 1
                self._install_log.append((self._install_log_seq, line))
                if len(self._install_log) > 3000:
                    self._install_log = self._install_log[-3000:]
                low = line.lower()
                if self._install_state["progress"] >= 84 and self._install_state["running"]:
                    if "downloading" in low or "installing" in low:
                        self._install_state["stage"] = f"Compilação de teste: {line.strip()[:90]}"
                    elif line.startswith("Compiling "):
                        self._install_state["progress"] = min(97, self._install_state["progress"] + 1)
                        self._install_state["stage"] = "Compilação de teste: compilando firmware..."
                    elif "linking" in low:
                        self._install_state["progress"] = max(self._install_state["progress"], 97)
                        self._install_state["stage"] = "Compilação de teste: linkando firmware..."

        def _on_progress(pct: int, stage: str) -> None:
            with self._install_lock:
                self._install_state["progress"] = int(pct)
                self._install_state["stage"] = str(stage)
            _log(f"[EUFI] {pct}% — {stage}")

        def _worker() -> None:
            try:
                report = self.engine.install(
                    project_path=project_path,
                    selected_modules=selected_modules,
                    options=options,
                    selected_env=env_name or None,
                    overwrite_conflicts=overwrite_conflicts,
                    expected_plan_fingerprint=expected_plan_fingerprint or None,
                    run_compile_test=run_compile_test,
                    progress_cb=_on_progress,
                    log_cb=_log,
                    proc_holder=self._install_proc_holder,
                )
                with self._install_lock:
                    self._install_state["running"] = False
                    self._install_state["done"] = True
                    self._install_state["progress"] = 100 if report.success else self._install_state["progress"]
                    self._install_state["stage"] = (
                        "Instalação concluída!" if report.success else "Instalação interrompida."
                    )
                    self._install_state["result"] = report.to_dict()
            except Exception as exc:  # noqa: BLE001
                err_obj = classify_exception(exc, operation_stage="install")
                with self._install_lock:
                    self._install_state["running"] = False
                    self._install_state["done"] = True
                    self._install_state["error"] = err_obj.message
                    self._install_state["error_info"] = err_obj.to_dict()
                    self._install_state["stage"] = f"Erro [{err_obj.code}] durante a instalação."

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True}

    def poll_install_progress(self, since_seq: int = 0) -> dict[str, Any]:
        with self._install_lock:
            lines = [txt for seq, txt in self._install_log if seq > int(since_seq)]
            return {
                "ok": True,
                **self._install_state,
                "log_seq": self._install_log_seq,
                "log_lines": lines,
            }

    def cancel_install_build(self) -> dict[str, Any]:
        proc = self._install_proc_holder.get("proc")
        if proc is not None and proc.poll() is None:
            self._install_proc_holder["cancelled"] = True
            proc.kill()
            return {"ok": True}
        return {"ok": False, "error": "Nenhuma compilação de teste em execução."}

    def delete_project_backup(self, project_path: str, backup_id: str) -> dict[str, Any]:
        try:
            res = delete_backup(project_path, backup_id)
            return {"ok": True, **res}
        except Exception as exc:  # noqa: BLE001
            return self._error_response(exc, stage="backup")

    def prune_project_backups(self, project_path: str, keep_latest: int = 3) -> dict[str, Any]:
        try:
            res = prune_backups(project_path, keep_latest=int(keep_latest))
            return {"ok": True, **res}
        except Exception as exc:  # noqa: BLE001
            return self._error_response(exc, stage="backup")

    def restore_project_backup(self, project_path: str, backup_id: str) -> dict[str, Any]:
        try:
            rec = restore_backup(project_path, backup_id)
            return {"ok": True, "restored": rec.to_dict()}
        except Exception as exc:  # noqa: BLE001
            return self._error_response(exc, stage="restore")

    def get_operation_logs(self, project_path: str) -> dict[str, Any]:
        try:
            return {"ok": True, "logs": list_operation_logs(project_path)}
        except Exception as exc:  # noqa: BLE001
            return self._error_response(exc, stage="logs")

    def run_health_check(self, project_path: str | None = None) -> dict[str, Any]:
        try:
            rep = run_doctor(project_path=project_path or None)
            return {"ok": True, "report": rep.to_dict()}
        except Exception as exc:  # noqa: BLE001
            return self._error_response(exc, stage="doctor")

    def resolve_incomplete_operation(
        self, project_path: str, operation_id: str, resolution: str = "abandoned"
    ) -> dict[str, Any]:
        try:
            rec = mark_operation_resolved(project_path, operation_id, resolution=resolution)
            return {"ok": True, "operation": rec.to_dict()}
        except Exception as exc:  # noqa: BLE001
            return self._error_response(exc, stage="journal")

    # --- Connected Devices, Compile/Flash & Live Serial Monitor ---

    def list_devices(self) -> dict[str, Any]:
        try:
            return {"ok": True, "devices": list_serial_devices()}
        except Exception as exc:  # noqa: BLE001
            resp = self._error_response(exc, stage="serial")
            resp["devices"] = []
            return resp

    def start_pio_action(
        self,
        project_path: str,
        action: str,
        env_name: str | None = None,
        port: str | None = None,
        upload_speed: int | None = None,
    ) -> dict[str, Any]:
        if not project_path:
            return {"ok": False, "error": "Select and analyze a project first."}
        # Automatically release the COM port before flashing or erasing
        if action in {"upload", "uploadfs", "erase"} and self.serial_monitor.is_connected():
            self.serial_monitor.disconnect()
        return self.pio_runner.start(
            action=action,
            project_root=project_path,
            environment=env_name or None,
            port=port or None,
            upload_speed=int(upload_speed) if upload_speed else None,
        )

    def cancel_pio_action(self) -> dict[str, Any]:
        return self.pio_runner.cancel()

    def poll_pio_output(self, since_seq: int = 0) -> dict[str, Any]:
        return self.pio_runner.poll(since_seq=int(since_seq))

    def serial_connect(self, port: str, baudrate: int = 115200) -> dict[str, Any]:
        if not port:
            return {"ok": False, "error": "Select a COM/serial port first."}
        return self.serial_monitor.connect(port=port, baudrate=int(baudrate))

    def serial_disconnect(self) -> dict[str, Any]:
        return self.serial_monitor.disconnect()

    def serial_send(self, text: str) -> dict[str, Any]:
        return self.serial_monitor.send(text=text, newline=True)

    def serial_reset_esp(self) -> dict[str, Any]:
        return self.serial_monitor.reset_esp()

    def serial_clear(self) -> dict[str, Any]:
        return self.serial_monitor.clear()

    def poll_serial(self, since_seq: int = 0) -> dict[str, Any]:
        return self.serial_monitor.poll(since_seq=int(since_seq))

    def open_url_in_browser(self, url: str) -> dict[str, Any]:
        if not url.startswith(("http://", "https://")):
            return {"ok": False, "error": "Only http:// or https:// URLs are allowed."}
        webbrowser.open(url)
        return {"ok": True}

    def copy_to_clipboard(self, text: str) -> dict[str, Any]:
        """Copy text reliably to the OS clipboard (works even on file:// WebView2 origins)."""
        payload = str(text or "")
        try:
            if sys.platform == "win32":
                kwargs: dict[str, Any] = {}
                if hasattr(subprocess, "CREATE_NO_WINDOW"):
                    kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
                # Use PowerShell Set-Clipboard via stdin to preserve UTF-8 accents/newlines accurately
                subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-Command",
                        "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; $t = [Console]::In.ReadToEnd(); Set-Clipboard -Value $t",
                    ],
                    input=payload.encode("utf-8"),
                    check=True,
                    timeout=5,
                    **kwargs,
                )
                return {"ok": True}
            return {"ok": False, "error": "Native clipboard fallback only configured for Windows."}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}


def launch_gui(initial_project: str | None = None) -> None:
    """Start the PyWebView desktop window."""
    try:
        import webview  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "pywebview is required to run the desktop GUI. Install it with: pip install pywebview"
        ) from exc

    web_dir = resource_path("installer", "gui", "web")
    index_html = (web_dir / "index.html").resolve()
    api = DesktopApi(initial_project=initial_project)

    window = webview.create_window(
        title=f"{__app_name__} v{__version__}",
        url=index_html.as_uri(),
        js_api=api,
        width=1260,
        height=850,
        min_size=(960, 660),
        text_select=True,
    )
    api.attach_window(window)
    window.events.closing += api.shutdown
    webview.start(debug=False)


def main() -> None:
    initial = sys.argv[1] if len(sys.argv) > 1 else None
    launch_gui(initial_project=initial)


if __name__ == "__main__":
    main()
