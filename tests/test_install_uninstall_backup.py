"""End-to-end tests for preview, backup, idempotent install, conflict safety, uninstall, and restore."""

from pathlib import Path

from installer.core.backup import create_backup, delete_backup, list_backups, prune_backups, restore_backup
from installer.core.engine import InstallerEngine


def _create_sample_project(root: Path) -> Path:
    (root / "platformio.ini").write_text(
        """[env:esp32dev]
platform = espressif32
board = esp32dev
framework = arduino
monitor_speed = 115200
lib_deps =
    some/UserLib@^1.0.0
""",
        encoding="utf-8",
    )
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "main.cpp").write_text(
        "#include <Arduino.h>\n// USER CODE\nvoid setup() {}\nvoid loop() {}\n",
        encoding="utf-8",
    )
    return root


def test_full_install_idempotency_and_zero_hardcoded_passwords(tmp_path: Path) -> None:
    proj = _create_sample_project(tmp_path)
    original_main = (proj / "src" / "main.cpp").read_text(encoding="utf-8")
    engine = InstallerEngine()

    all_mods = [
        "eufi-device-settings",
        "eufi-wifi",
        "eufi-ap",
        "eufi-web-dashboard",
        "eufi-ota",
    ]
    plan = engine.preview_install(proj, selected_modules=all_mods)
    assert plan.can_proceed is True
    assert "eufi-core" in plan.auto_added_dependencies
    assert "eufi-security" in plan.auto_added_dependencies
    assert any(a.path == "platformio.ini" and a.action == "patch" for a in plan.file_actions)

    report = engine.install(proj, selected_modules=all_mods)
    assert report.success is True
    assert report.backup_id != ""
    assert len(list_backups(proj)) == 1
    # User code in main.cpp MUST be preserved while EUFI hooks are auto-injected with managed tags
    patched_main = (proj / "src" / "main.cpp").read_text(encoding="utf-8")
    assert "// USER CODE" in patched_main
    assert "#include <EufiFramework.h> // [eufi-managed]" in patched_main
    assert "eufi.begin(); // [eufi-managed]" in patched_main
    assert "eufi.loop(); // [eufi-managed]" in patched_main
    assert "src/main.cpp" in report.patched_files
    # User's existing lib_deps MUST remain intact alongside EUFI's managed dependency
    ini_text = (proj / "platformio.ini").read_text(encoding="utf-8")
    assert "some/UserLib@^1.0.0" in ini_text
    assert "bblanchon/ArduinoJson@^7.2.0" in ini_text
    # Generated facade and PROGMEM assets exist
    assert (proj / "lib" / "eufi" / "EufiFramework.h").is_file()
    assert (proj / "lib" / "eufi" / "EufiWebAssets.h").is_file()
    assert not (proj / "data" / "eufi" / "index.html.gz").exists()

    # Verify security policy: no hardcoded default password in generated config/code
    config_h = (proj / "lib" / "eufi" / "EufiConfig.h").read_text(encoding="utf-8")
    assert "admin123" not in config_h.lower()
    assert "password" not in config_h.lower() or "do not store passwords" in config_h.lower()

    # Idempotent re-install should skip all unchanged files
    second = engine.install(proj, selected_modules=all_mods)
    assert second.success is True
    assert len(second.created_files) == 0
    assert len(second.updated_files) == 0
    assert len(second.patched_files) == 0
    assert len(second.skipped_files) > 0


def test_littlefs_option_deploys_data_assets_and_flag(tmp_path: Path) -> None:
    proj = _create_sample_project(tmp_path)
    engine = InstallerEngine()
    report = engine.install(
        proj,
        selected_modules=["eufi-web-dashboard"],
        options={"eufi-web-dashboard": {"storage_mode": "littlefs"}},
    )
    assert report.success is True
    assert (proj / "data" / "eufi" / "index.html.gz").is_file()
    assert "#define EUFI_WEB_USE_LITTLEFS 1" in (proj / "lib" / "eufi" / "EufiConfig.h").read_text(encoding="utf-8")
    assert "board_build.filesystem = littlefs" in (proj / "platformio.ini").read_text(encoding="utf-8")


def test_conflict_prevents_silent_overwrite_and_uninstall_preserves_user_edits(tmp_path: Path) -> None:
    proj = _create_sample_project(tmp_path)
    # Pre-create an unmanaged file at a target path
    (proj / "lib" / "eufi").mkdir(parents=True)
    (proj / "lib" / "eufi" / "EufiWifiManager.h").write_text("// MY CUSTOM FILE\n", encoding="utf-8")

    engine = InstallerEngine()
    plan = engine.preview_install(proj, selected_modules=["eufi-wifi"])
    assert plan.can_proceed is False
    assert any(c.path == "lib/eufi/EufiWifiManager.h" for c in plan.conflicts)

    blocked_report = engine.install(proj, selected_modules=["eufi-wifi"])
    assert blocked_report.success is False
    assert (proj / "lib" / "eufi" / "EufiWifiManager.h").read_text(encoding="utf-8") == "// MY CUSTOM FILE\n"

    # Now approve overwrite explicitly
    ok_report = engine.install(proj, selected_modules=["eufi-wifi"], overwrite_conflicts=True)
    assert ok_report.success is True

    # Simulate user manually editing a managed file after install
    wifi_cpp = proj / "lib" / "eufi" / "EufiWifiManager.cpp"
    wifi_cpp.write_text(wifi_cpp.read_text(encoding="utf-8") + "\n// user tweak\n", encoding="utf-8")

    # Uninstall eufi-wifi: modified file MUST be preserved (not silently deleted)
    uninst = engine.uninstall(proj, module_ids=["eufi-wifi"])
    assert uninst.success is True
    assert wifi_cpp.is_file()
    assert any("Preserved" in w for w in uninst.warnings)


def test_uninstall_all_and_backup_restore_roundtrip(tmp_path: Path) -> None:
    proj = _create_sample_project(tmp_path)
    original_ini = (proj / "platformio.ini").read_text(encoding="utf-8")
    engine = InstallerEngine()

    inst = engine.install(proj, selected_modules=["eufi-wifi", "eufi-ota"])
    assert inst.success is True
    pre_install_backup = inst.backup_id

    # Cannot uninstall eufi-security while eufi-ota still depends on it
    bad_uninst = engine.uninstall(proj, module_ids=["eufi-security"])
    assert bad_uninst.success is False
    assert any("eufi-ota" in e for e in bad_uninst.errors)

    # Uninstall everything cleanly
    clean_uninst = engine.uninstall(
        proj, module_ids=["eufi-ota", "eufi-security", "eufi-wifi", "eufi-core"]
    )
    assert clean_uninst.success is True
    assert not (proj / "lib" / "eufi" / "EufiFramework.h").exists()
    assert (proj / "platformio.ini").read_text(encoding="utf-8").strip() == original_ini.strip()

    # Re-install then restore from pre-install backup
    engine.install(proj, selected_modules=["eufi-wifi"])
    assert (proj / "lib" / "eufi" / "EufiWifiManager.h").is_file()

    restore_backup(proj, pre_install_backup)
    assert not (proj / "lib" / "eufi" / "EufiWifiManager.h").exists()
    assert (proj / "platformio.ini").read_text(encoding="utf-8").strip() == original_ini.strip()


def test_backup_delete_prune_and_install_progress_callbacks(tmp_path: Path) -> None:
    proj = _create_sample_project(tmp_path)
    for i in range(5):
        create_backup(proj, reason=f"snap-{i}")
    assert len(list_backups(proj)) == 5

    # Delete a single backup
    oldest = list_backups(proj)[-1]
    del_res = delete_backup(proj, oldest.backup_id)
    assert del_res["deleted_id"] == oldest.backup_id
    assert len(list_backups(proj)) == 4

    # Prune keeping latest 2
    pruned = prune_backups(proj, keep_latest=2)
    assert pruned["removed_count"] == 2
    assert pruned["remaining_count"] == 2
    assert len(list_backups(proj)) == 2

    # Install progress callback emits ordered stages ending at 100%
    events: list[tuple[int, str]] = []
    engine = InstallerEngine()
    rep = engine.install(
        proj,
        selected_modules=["eufi-wifi"],
        progress_cb=lambda pct, stage: events.append((pct, stage)),
    )
    assert rep.success is True
    assert len(events) >= 5
    assert events[-1][0] == 100
    assert [pct for pct, _ in events] == sorted(pct for pct, _ in events)
