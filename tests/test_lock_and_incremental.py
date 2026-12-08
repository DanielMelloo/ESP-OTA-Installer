"""Tests for open/locked file pre-flight checks and incremental package installation."""

import os
import stat
from pathlib import Path

from installer.core.detector import detect_project
from installer.core.diagnostics import diagnose_project
from installer.core.engine import InstallerEngine
from installer.core.file_lock import check_file_writable


def _make_project(root: Path) -> Path:
    (root / "platformio.ini").write_text(
        "[env:esp32dev]\nplatform = espressif32\nboard = esp32dev\nframework = arduino\n",
        encoding="utf-8",
    )
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "main.cpp").write_text(
        "#include <Arduino.h>\nvoid setup() {\n    Serial.begin(115200);\n}\nvoid loop() {}\n",
        encoding="utf-8",
    )
    return root


def test_readonly_and_open_locked_main_cpp_blocks_install_before_mutation(tmp_path: Path) -> None:
    proj = _make_project(tmp_path)
    main_cpp = proj / "src" / "main.cpp"
    engine = InstallerEngine()

    # 1. Read-only check
    os.chmod(main_cpp, stat.S_IREAD)
    try:
        ok, reason = check_file_writable(main_cpp)
        assert ok is False
        assert "read-only" in reason.lower()

        diag = diagnose_project(detect_project(proj))
        assert any(i.code == "FILE_LOCKED_OR_READONLY" for i in diag.warnings)

        plan = engine.preview_install(proj, ["eufi-wifi"], overwrite_conflicts=True)
        assert plan.can_proceed is False
        assert any(c.path == "src/main.cpp" for c in plan.conflicts)

        report = engine.install(proj, ["eufi-wifi"], overwrite_conflicts=True)
        assert report.success is False
        assert report.backup_id == ""  # Failed pre-flight before creating backup or touching disk
    finally:
        os.chmod(main_cpp, stat.S_IREAD | stat.S_IWRITE)

    # 2. On Windows, an open file handle held by another reader/writer is also caught
    if os.name == "nt":
        with main_cpp.open("rb"):
            ok2, reason2 = check_file_writable(main_cpp)
            assert ok2 is False
            assert "open" in reason2.lower() or "locked" in reason2.lower()

            plan2 = engine.preview_install(proj, ["eufi-wifi"])
            assert plan2.can_proceed is False
            assert any(c.path == "src/main.cpp" for c in plan2.conflicts)

    # 3. Once closed & writable, install succeeds cleanly
    ok_after, _ = check_file_writable(main_cpp)
    assert ok_after is True
    final_rep = engine.install(proj, ["eufi-wifi"])
    assert final_rep.success is True


def test_incremental_package_addition_preserves_existing_modules_and_options(tmp_path: Path) -> None:
    proj = _make_project(tmp_path)
    engine = InstallerEngine()

    # Phase A: Install only eufi-wifi with custom HTTP port 8080
    r1 = engine.install(
        proj,
        selected_modules=["eufi-wifi"],
        options={"eufi-core": {"http_port": 8080}},
    )
    assert r1.success is True
    info1 = detect_project(proj)
    assert set(info1.installed_modules) == {"eufi-core", "eufi-wifi"}

    # Phase B: Add eufi-ota incrementally without passing eufi-wifi or http_port again
    r2 = engine.install(proj, selected_modules=["eufi-ota"])
    assert r2.success is True
    info2 = detect_project(proj)
    assert set(info2.installed_modules) == {"eufi-core", "eufi-wifi", "eufi-security", "eufi-ota"}

    # Existing module options MUST be preserved and facade MUST include both old and new modules
    cfg = (proj / "lib" / "eufi" / "EufiConfig.h").read_text(encoding="utf-8")
    assert "#define EUFI_HTTP_PORT 8080" in cfg
    facade = (proj / "lib" / "eufi" / "EufiFramework.h").read_text(encoding="utf-8")
    assert "EufiWifiManager" in facade
    assert "EufiOtaManager" in facade


def test_incremental_addition_works_even_when_state_json_missing(tmp_path: Path) -> None:
    proj = _make_project(tmp_path)
    engine = InstallerEngine()

    r1 = engine.install(proj, selected_modules=["eufi-wifi"])
    assert r1.success is True

    # Simulate git clone where .eufi/state.json was ignored
    state_file = proj / ".eufi" / "state.json"
    state_file.unlink()

    info = detect_project(proj)
    assert info.has_existing_eufi is True
    assert set(info.installed_modules) == {"eufi-core", "eufi-wifi"}

    # Adding eufi-ap incrementally should succeed with zero false conflicts and keep eufi-wifi!
    plan = engine.preview_install(proj, selected_modules=["eufi-ap"])
    assert plan.can_proceed is True
    assert {"eufi-core", "eufi-wifi", "eufi-ap"}.issubset(set(plan.resolved_modules))

    r2 = engine.install(proj, selected_modules=["eufi-ap"])
    assert r2.success is True
    facade = (proj / "lib" / "eufi" / "EufiFramework.h").read_text(encoding="utf-8")
    assert "EufiWifiManager" in facade
    assert "EufiApManager" in facade


def test_nat_router_auto_upgrades_and_reverts_platformio_platform(tmp_path: Path) -> None:
    proj = _make_project(tmp_path)
    original_ini = (proj / "platformio.ini").read_text(encoding="utf-8")
    engine = InstallerEngine()

    plan = engine.preview_install(proj, selected_modules=["eufi-nat-router"])
    assert plan.can_proceed is True
    assert {"eufi-core", "eufi-wifi", "eufi-ap", "eufi-nat-router"} == set(plan.resolved_modules)
    ini_action = next(a for a in plan.file_actions if a.path == "platformio.ini")
    assert "pioarduino" in ini_action.diff_preview

    rep = engine.install(proj, selected_modules=["eufi-nat-router"])
    assert rep.success is True
    upgraded_ini = (proj / "platformio.ini").read_text(encoding="utf-8")
    assert "pioarduino/platform-espressif32" in upgraded_ini
    assert "; [eufi-backup-platform] platform = espressif32" in upgraded_ini

    # Diagnostics now recognize pioarduino as NAT-capable
    diag = diagnose_project(detect_project(proj))
    assert diag.compatible is True
    assert diag.capabilities["nat_routing_enabled"] is True

    # Config header has NAT defines
    cfg = (proj / "lib" / "eufi" / "EufiConfig.h").read_text(encoding="utf-8")
    assert "#define EUFI_MODULE_NAT_ROUTER 1" in cfg
    assert '#define EUFI_NAT_AP_IP "192.168.40.1"' in cfg

    # Uninstalling eufi-nat-router cleanly restores original `platform = espressif32`
    uninst = engine.uninstall(proj, module_ids=["eufi-nat-router"])
    assert uninst.success is True
    reverted_ini = (proj / "platformio.ini").read_text(encoding="utf-8")
    assert "pioarduino" not in reverted_ini
    assert "platform = espressif32" in reverted_ini
    assert "; [eufi-backup-platform]" not in reverted_ini

    # Full uninstall restores exact original platformio.ini
    uninst_all = engine.uninstall(proj, module_ids=["eufi-ap", "eufi-wifi", "eufi-core"])
    assert uninst_all.success is True
    assert (proj / "platformio.ini").read_text(encoding="utf-8").strip() == original_ini.strip()
