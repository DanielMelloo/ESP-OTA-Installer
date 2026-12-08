"""Mandatory Phase 1A tests: centralized path confinement, symlink escape, manifest & state hardening."""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

import pytest

from installer.core.backup import create_backup, restore_backup
from installer.core.catalog import ModuleCatalog, default_packages_dir
from installer.core.engine import InstallerEngine
from installer.core.paths import PathValidationError, resolve_inside, validate_relative_path


def _make_pio_project(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "platformio.ini").write_text(
        "[env:esp32dev]\nplatform = espressif32\nboard = esp32dev\nframework = arduino\n",
        encoding="utf-8",
    )
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "main.cpp").write_text(
        "#include <Arduino.h>\nvoid setup(){}\nvoid loop(){}\n",
        encoding="utf-8",
    )
    return root


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        ".",
        "./",
        "../outside.txt",
        "sub/../../outside.txt",
        "..\\outside.txt",
        "a\\b\\..\\..\\..\\outside.txt",
        "/etc/passwd",
        "\\Windows\\System32\\cmd.exe",
        "C:\\Windows\\System32\\cmd.exe",
        "C:/Windows/System32/cmd.exe",
        "D:relative_drive.txt",
        "\\\\server\\share\\file.txt",
        "//server/share/file.txt",
        "lib/eufi/evil\x00.h",
    ],
)
def test_resolve_inside_rejects_traversal_absolute_drive_unc_and_null(
    tmp_path: Path, bad_path: str
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    with pytest.raises(PathValidationError) as exc_info:
        resolve_inside(root, bad_path)
    assert exc_info.value.code == "PATH_OUTSIDE_ROOT"


@pytest.mark.unit
def test_resolve_inside_accepts_unicode_spaces_accents_and_mixed_separators(
    tmp_path: Path,
) -> None:
    root = tmp_path / "Projeto ESP32 — Produção"
    root.mkdir()
    p1 = resolve_inside(root, "lib/eufi/Módulo Áéíóú 01/arquivo teste.h")
    assert p1.is_relative_to(root.resolve())
    assert p1.name == "arquivo teste.h"

    p2 = resolve_inside(root, "lib\\eufi/sub pasta\\header_v2.h")
    assert p2.is_relative_to(root.resolve())
    assert p2.name == "header_v2.h"
    assert validate_relative_path("lib\\eufi/sub pasta\\header_v2.h") == (
        "lib",
        "eufi",
        "sub pasta",
        "header_v2.h",
    )


@pytest.mark.unit
def test_resolve_inside_rejects_symlink_pointing_outside_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("top-secret", encoding="utf-8")

    link_file = root / "link_to_secret.txt"
    try:
        os.symlink(secret, link_file)
    except OSError:
        pytest.skip("OS environment does not permit creating symlinks without elevated privilege.")

    with pytest.raises(PathValidationError) as exc_info:
        resolve_inside(root, "link_to_secret.txt")
    assert exc_info.value.code == "PATH_OUTSIDE_ROOT"


@pytest.mark.unit
def test_resolve_inside_rejects_simulated_symlink_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = (tmp_path / "root").resolve()
    outside = (tmp_path / "outside" / "escape.txt").resolve()
    root.mkdir()
    link_candidate = root / "evil_link"

    orig_is_symlink = Path.is_symlink
    orig_resolve = Path.resolve

    def fake_is_symlink(self: Path) -> bool:
        if self == link_candidate:
            return True
        return orig_is_symlink(self)

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self == link_candidate:
            return outside
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    monkeypatch.setattr(Path, "resolve", fake_resolve)

    with pytest.raises(PathValidationError) as exc_info:
        resolve_inside(root, "evil_link")
    assert exc_info.value.code == "PATH_OUTSIDE_ROOT"


@pytest.mark.unit
def test_malicious_manifest_source_and_target_traversal_are_blocked(tmp_path: Path) -> None:
    outside_secret = tmp_path / "fora.txt"
    outside_secret.write_text("SHOULD NOT BE READ", encoding="utf-8")

    pkg_repo = tmp_path / "custom_pkgs"
    bad_pkg = pkg_repo / "evil-mod"
    (bad_pkg / "src").mkdir(parents=True)
    (bad_pkg / "src" / "ok.h").write_text("#pragma once\n", encoding="utf-8")

    manifest = {
        "id": "evil-mod",
        "name": "Evil Module",
        "version": "1.0.0",
        "description": "Attempts path traversal",
        "category": "test",
        "trust_level": "official",
        "dependencies": {"modules": ["eufi-core"]},
        "files": [
            {"source": "../../fora.txt", "target": "lib/eufi/stolen.h"},
            {"source": "src/ok.h", "target": "../../arquivo.h"},
        ],
    }
    (bad_pkg / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    catalog = ModuleCatalog([default_packages_dir(), pkg_repo])
    mod = catalog.get("evil-mod")
    assert mod.verified is False
    assert any("Invalid manifest source" in w for w in mod.verification_warnings)
    assert any("Invalid manifest target" in w for w in mod.verification_warnings)

    proj = _make_pio_project(tmp_path / "proj")
    engine = InstallerEngine(catalog=catalog)
    # Even with allow_unverified=True and overwrite_conflicts=True, path escapes MUST be blocked!
    plan = engine.preview_install(
        proj,
        selected_modules=["evil-mod"],
        allow_unverified=True,
        overwrite_conflicts=True,
    )
    assert plan.can_proceed is False
    assert len(plan.conflicts) >= 2
    assert any("PATH_OUTSIDE_ROOT" in c.reason for c in plan.conflicts)

    rep = engine.install(
        proj,
        selected_modules=["evil-mod"],
        allow_unverified=True,
        overwrite_conflicts=True,
    )
    assert rep.success is False
    assert not (tmp_path / "arquivo.h").exists()


@pytest.mark.unit
def test_duplicate_target_collision_between_managed_files_is_blocked(tmp_path: Path) -> None:
    pkg_repo = tmp_path / "dup_pkgs"
    for slug in ("mod-a", "mod-b"):
        pdir = pkg_repo / slug
        (pdir / "src").mkdir(parents=True)
        (pdir / "src" / "same.h").write_text(f"// from {slug}\n", encoding="utf-8")
        (pdir / "manifest.json").write_text(
            json.dumps(
                {
                    "id": slug,
                    "name": slug,
                    "version": "1.0.0",
                    "description": "collision test",
                    "category": "test",
                    "trust_level": "official",
                    "dependencies": {"modules": ["eufi-core"]},
                    "files": [{"source": "src/same.h", "target": "lib/eufi/shared_collision.h"}],
                }
            ),
            encoding="utf-8",
        )

    catalog = ModuleCatalog([default_packages_dir(), pkg_repo])
    proj = _make_pio_project(tmp_path / "proj_dup")
    engine = InstallerEngine(catalog=catalog)

    plan = engine.preview_install(proj, selected_modules=["mod-a", "mod-b"])
    assert plan.can_proceed is False
    assert any("Duplicate managed target path collision" in c.reason for c in plan.conflicts)


@pytest.mark.integration
def test_tampered_state_json_cannot_delete_external_file_on_uninstall(tmp_path: Path) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_text("DO NOT DELETE ME", encoding="utf-8")

    proj = _make_pio_project(tmp_path / "proj_state")
    engine = InstallerEngine()
    rep = engine.install(proj, selected_modules=["eufi-wifi"])
    assert rep.success is True

    # Tamper with .eufi/state.json to inject an external traversal path
    state_file = proj / ".eufi" / "state.json"
    state_data = json.loads(state_file.read_text(encoding="utf-8"))
    state_data["modules"]["eufi-wifi"]["managed_files"]["../victim.txt"] = "0" * 64
    state_file.write_text(json.dumps(state_data, indent=2), encoding="utf-8")

    uninst = engine.uninstall(proj, module_ids=["eufi-wifi"], force_modified=True)
    assert uninst.success is False
    assert any("PATH_OUTSIDE_ROOT" in e for e in uninst.errors)
    assert victim.is_file()
    assert victim.read_text(encoding="utf-8") == "DO NOT DELETE ME"


@pytest.mark.integration
def test_backup_restore_rejects_zip_traversal_and_absolute_paths_without_wiping_project(
    tmp_path: Path,
) -> None:
    proj = _make_pio_project(tmp_path / "proj_zip")
    bk = create_backup(proj, reason="baseline")

    # Replace archive with a malicious Zip Slip archive and clear archive_sha256 to exercise path validation
    with zipfile.ZipFile(bk.archive_path, "w") as zf:
        zf.writestr("../escaped.txt", "pwned")
    meta = proj / ".eufi" / "backups" / f"{bk.backup_id}.json"
    mdata = json.loads(meta.read_text(encoding="utf-8"))
    mdata["archive_sha256"] = ""
    meta.write_text(json.dumps(mdata, indent=2), encoding="utf-8")

    with pytest.raises(PathValidationError):
        restore_backup(proj, bk.backup_id)

    # Original project files must remain intact (restore aborted before deletion)
    assert (proj / "platformio.ini").is_file()
    assert (proj / "src" / "main.cpp").is_file()
    assert not (tmp_path / "escaped.txt").exists()
