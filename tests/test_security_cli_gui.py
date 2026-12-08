"""Tests for secret redaction, CLI subcommands, and PyWebView DesktopApi bridge."""

import json
from pathlib import Path

from installer.cli import main as cli_main
from installer.core.security_audit import redact_data, redact_text
from installer.gui.app import DesktopApi


def test_secret_redaction_strips_passwords_and_tokens() -> None:
    raw = 'Authorization: Bearer superSecretToken123\n{"password": "myWifiPassword!", "ssid": "LabNet"}'
    redacted = redact_text(raw)
    assert "superSecretToken123" not in redacted
    assert "myWifiPassword!" not in redacted
    assert "LabNet" in redacted

    nested = redact_data({"wifi_pass": "abc12345", "nested": [{"token": "xyz987", "name": "esp"}]})
    assert nested["wifi_pass"] == "[REDACTED]"
    assert nested["nested"][0]["token"] == "[REDACTED]"
    assert nested["nested"][0]["name"] == "esp"


def test_cli_inspect_preview_install_and_backups(tmp_path: Path, capsys) -> None:
    (tmp_path / "platformio.ini").write_text(
        "[env:esp32dev]\nplatform = espressif32\nboard = esp32dev\nframework = arduino\n",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.cpp").write_text("void setup(){}\nvoid loop(){}\n", encoding="utf-8")

    assert cli_main(["inspect", str(tmp_path), "--json"]) == 0
    inspected = json.loads(capsys.readouterr().out)
    assert inspected["board_family"] == "esp32"

    assert cli_main(["install", str(tmp_path), "-m", "eufi-wifi", "--json"]) == 0
    installed = json.loads(capsys.readouterr().out)
    assert installed["success"] is True
    assert installed["backup_id"]

    assert cli_main(["backups", str(tmp_path), "--json"]) == 0
    backups = json.loads(capsys.readouterr().out)
    assert len(backups) == 1


def test_desktop_api_bridge_end_to_end(tmp_path: Path) -> None:
    (tmp_path / "platformio.ini").write_text(
        "[env:esp32dev]\nplatform = espressif32\nboard = esp32dev\nframework = arduino\n",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.cpp").write_text("void setup(){}\nvoid loop(){}\n", encoding="utf-8")

    api = DesktopApi()
    analysis = api.analyze_project(str(tmp_path))
    assert analysis["ok"] is True
    assert analysis["diagnostics"]["compatible"] is True
    assert len(analysis["modules"]) == 8

    preview = api.preview_install(str(tmp_path), ["eufi-web-dashboard", "eufi-wifi"])
    assert preview["ok"] is True
    assert preview["plan"]["can_proceed"] is True

    res = api.run_install(str(tmp_path), ["eufi-web-dashboard", "eufi-wifi"])
    assert res["ok"] is True
    assert res["report"]["success"] is True

    after = api.analyze_project(str(tmp_path))
    assert "eufi-web-dashboard" in after["project"]["installed_modules"]
    assert len(after["backups"]) == 1
