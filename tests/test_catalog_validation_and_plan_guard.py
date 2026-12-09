"""Tests for Phase 5B: strict catalog manifest/graph validation and concurrent plan invalidation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from installer.core.catalog import ModuleCatalog
from installer.core.engine import InstallerEngine
from installer.models.errors import CONFLICT_DETECTED


def _write_pkg(base: Path, mod_id: str, manifest: dict, files: dict[str, str] | None = None) -> None:
    pdir = base / mod_id
    pdir.mkdir(parents=True, exist_ok=True)
    for rel, content in (files or {}).items():
        fp = pdir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    (pdir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def _make_pio_project(tmp_path: Path) -> Path:
    (tmp_path / "platformio.ini").write_text(
        "[env:main]\nplatform = espressif32\nboard = esp32dev\nframework = arduino\n",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src" / "main.cpp").write_text("void setup(){}\nvoid loop(){}\n", encoding="utf-8")
    return tmp_path


@pytest.mark.unit
def test_official_catalog_passes_strict_validation() -> None:
    catalog = ModuleCatalog()
    assert catalog.validate_catalog() == []


@pytest.mark.unit
def test_manifest_invalid_semver_id_and_option_bounds_flagged(tmp_path: Path) -> None:
    _write_pkg(
        tmp_path,
        "bad-pkg",
        {
            "id": "INVALID ID!",
            "name": "Bad",
            "version": "not-semver",
            "trust_level": "official",
            "options": [
                {"key": "port", "label": "Port", "type": "int", "default": 99999, "min": 1, "max": 65535},
                {"key": "mode", "label": "Mode", "type": "select", "default": "bad", "choices": ["a", "b"]},
            ],
            "files": [],
        },
    )
    catalog = ModuleCatalog([tmp_path])
    mod = catalog.get("INVALID ID!")
    assert mod.verified is False
    issues = catalog.validate_catalog()
    joined = "\n".join(issues)
    assert "Invalid module id" in joined
    assert "Invalid semver version" in joined
    assert "default 99999 > max 65535" in joined
    assert "not in choices" in joined


@pytest.mark.unit
def test_catalog_detects_missing_dep_cycles_and_cross_module_target_collisions(tmp_path: Path) -> None:
    _write_pkg(
        tmp_path,
        "mod-a",
        {
            "id": "mod-a",
            "name": "Mod A",
            "version": "1.0.0",
            "trust_level": "official",
            "dependencies": {"modules": ["mod-b"]},
            "files": [{"source": "src/a.h", "target": "lib/eufi/Shared.h"}],
        },
        files={"src/a.h": "// a\n"},
    )
    _write_pkg(
        tmp_path,
        "mod-b",
        {
            "id": "mod-b",
            "name": "Mod B",
            "version": "1.0.0",
            "trust_level": "official",
            "dependencies": {"modules": ["mod-a"]},
            "files": [{"source": "src/b.h", "target": "lib/eufi/Shared.h"}],
        },
        files={"src/b.h": "// b\n"},
    )
    _write_pkg(
        tmp_path,
        "mod-c",
        {
            "id": "mod-c",
            "name": "Mod C",
            "version": "1.0.0",
            "trust_level": "official",
            "dependencies": {"modules": ["missing-mod"]},
            "files": [],
        },
    )
    catalog = ModuleCatalog([tmp_path])
    issues = catalog.validate_catalog()
    joined = "\n".join(issues)
    assert "Missing dependency module 'missing-mod'" in joined
    assert "Circular module dependency" in joined
    assert "Target path collision on 'lib/eufi/Shared.h'" in joined


@pytest.mark.integration
def test_concurrent_file_edit_between_preview_and_install_invalidates_plan(tmp_path: Path) -> None:
    proj = _make_pio_project(tmp_path)
    engine = InstallerEngine()

    plan = engine.preview_install(proj, selected_modules=["eufi-core"])
    assert plan.can_proceed is True
    assert len(plan.plan_fingerprint) == 64

    # Simulate concurrent user edit to src/main.cpp after preview
    (proj / "src" / "main.cpp").write_text("// user edited concurrently\nvoid setup(){}\nvoid loop(){}\n", encoding="utf-8")

    blocked = engine.install(
        proj,
        selected_modules=["eufi-core"],
        expected_plan_fingerprint=plan.plan_fingerprint,
    )
    assert blocked.success is False
    assert blocked.mutated_project is False
    assert blocked.install_status == "blocked"
    assert blocked.structured_errors[0]["code"] == CONFLICT_DETECTED
    assert not (proj / "lib" / "eufi" / "EufiFramework.h").exists()

    # Re-preview and install with fresh fingerprint succeeds
    fresh_plan = engine.preview_install(proj, selected_modules=["eufi-core"])
    assert fresh_plan.plan_fingerprint != plan.plan_fingerprint
    ok = engine.install(
        proj,
        selected_modules=["eufi-core"],
        expected_plan_fingerprint=fresh_plan.plan_fingerprint,
    )
    assert ok.success is True
    assert ok.install_status == "succeeded"
