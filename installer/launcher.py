"""Dedicated entry point for PyInstaller portable Windows executable."""

from __future__ import annotations

import json
import sys

from installer.gui.app import DesktopApi, launch_gui
from installer.core.paths import is_frozen, resource_path


def run_self_test() -> int:
    """Verify bundled packages, GUI HTML assets, pyserial, and pywebview inside frozen EXE."""
    api = DesktopApi()
    cat = api.list_catalog()
    index_html = resource_path("installer", "gui", "web", "index.html")
    devices = api.list_devices()
    import webview  # noqa: F401

    report = {
        "ok": cat["ok"] and len(cat["modules"]) >= 7 and index_html.is_file() and devices["ok"],
        "frozen": is_frozen(),
        "module_count": len(cat["modules"]),
        "web_index_exists": index_html.is_file(),
        "devices_detected": len(devices["devices"]),
    }
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


def main() -> int:
    args = sys.argv[1:]
    if "--self-test" in args:
        return run_self_test()
    if args and args[0] == "--cli":
        from installer.cli import main as cli_main

        return cli_main(args[1:])
    initial_project = args[0] if args else None
    launch_gui(initial_project=initial_project)
    return 0


if __name__ == "__main__":
    sys.exit(main())
