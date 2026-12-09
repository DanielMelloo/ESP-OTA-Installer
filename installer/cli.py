"""Command-line interface for ESP Universal Framework Installer (EUFI)."""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from typing import Any

from installer import __app_name__, __version__
from installer.core.backup import list_backups, prune_backups, restore_backup
from installer.core.catalog import ModuleCatalog
from installer.core.detector import detect_project
from installer.core.diagnostics import diagnose_project
from installer.core.doctor import run_doctor
from installer.core.engine import InstallerEngine
from installer.models.errors import EufiError, classify_exception


def _parse_option_overrides(raw_opts: list[str] | None) -> dict[str, dict[str, Any]]:
    """Parse --opt module_id.key=value arguments into nested dict."""
    result: dict[str, dict[str, Any]] = {}
    for item in raw_opts or []:
        if "=" not in item or "." not in item.split("=", 1)[0]:
            raise ValueError(f"Invalid --opt format '{item}'. Expected module_id.key=value.")
        left, val_str = item.split("=", 1)
        mod_id, key = left.split(".", 1)
        val: Any = val_str
        if val_str.lower() in {"true", "false"}:
            val = val_str.lower() == "true"
        else:
            try:
                val = int(val_str)
            except ValueError:
                pass
        result.setdefault(mod_id, {})[key] = val
    return result


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eufi",
        description=f"{__app_name__} v{__version__}",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        default=False,
        help="Show technical details and stack trace on error.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="Detect project structure, board, and framework.")
    p_inspect.add_argument("project_path", help="Path to target ESP32 project directory.")
    p_inspect.add_argument("--env", dest="env_name", default=None, help="PlatformIO environment name.")
    p_inspect.add_argument("--json", action="store_true", dest="as_json", help="Output JSON.")

    p_diag = sub.add_parser("diagnose", help="Run compatibility, OTA, and networking diagnostics.")
    p_diag.add_argument("project_path", help="Path to target ESP32 project directory.")
    p_diag.add_argument("--env", dest="env_name", default=None, help="PlatformIO environment name.")
    p_diag.add_argument("--json", action="store_true", dest="as_json", help="Output JSON.")

    p_mods = sub.add_parser("modules", help="List available firmware modules in the catalog.")
    p_mods.add_argument("--json", action="store_true", dest="as_json", help="Output JSON.")

    p_prev = sub.add_parser("preview", help="Dry-run preview of files to create, patch, or conflict.")
    p_prev.add_argument("project_path", help="Path to target ESP32 project directory.")
    p_prev.add_argument("-m", "--modules", nargs="+", required=True, help="Module IDs to install.")
    p_prev.add_argument("--opt", action="append", default=[], help="Module option override (module.key=val).")
    p_prev.add_argument("--env", dest="env_name", default=None)
    p_prev.add_argument("--overwrite-conflicts", action="store_true")
    p_prev.add_argument("--json", action="store_true", dest="as_json")

    p_inst = sub.add_parser("install", help="Backup project and install selected firmware modules.")
    p_inst.add_argument("project_path", help="Path to target ESP32 project directory.")
    p_inst.add_argument("-m", "--modules", nargs="+", required=True, help="Module IDs to install.")
    p_inst.add_argument("--opt", action="append", default=[], help="Module option override (module.key=val).")
    p_inst.add_argument("--env", dest="env_name", default=None)
    p_inst.add_argument("--overwrite-conflicts", action="store_true")
    p_inst.add_argument("--compile-test", action="store_true", help="Run `pio run` after install.")
    p_inst.add_argument("--json", action="store_true", dest="as_json")

    p_uninst = sub.add_parser("uninstall", help="Backup and uninstall managed firmware modules.")
    p_uninst.add_argument("project_path", help="Path to target ESP32 project directory.")
    p_uninst.add_argument("-m", "--modules", nargs="+", required=True, help="Module IDs to uninstall.")
    p_uninst.add_argument("--force-modified", action="store_true")
    p_uninst.add_argument("--json", action="store_true", dest="as_json")

    p_bk = sub.add_parser("backups", help="List backups stored in project/.eufi/backups.")
    p_bk.add_argument("project_path", help="Path to target ESP32 project directory.")
    p_bk.add_argument("--json", action="store_true", dest="as_json")

    p_rest = sub.add_parser("restore", help="Restore project files from a backup ID.")
    p_rest.add_argument("project_path", help="Path to target ESP32 project directory.")
    p_rest.add_argument("backup_id", help="Backup identifier from `eufi backups`.")
    p_rest.add_argument("--json", action="store_true", dest="as_json")

    p_prune = sub.add_parser("prune-backups", help="Delete obsolete backups, keeping only the latest N.")
    p_prune.add_argument("project_path", help="Path to target ESP32 project directory.")
    p_prune.add_argument("--keep", type=int, default=3, help="Number of newest backups to keep (default: 3).")
    p_prune.add_argument("--json", action="store_true", dest="as_json")

    p_doc = sub.add_parser("doctor", help="Check Python, PlatformIO, catalog, disk, and optional project health.")
    p_doc.add_argument("project_path", nargs="?", default=None, help="Optional target project directory.")
    p_doc.add_argument("--json", action="store_true", dest="as_json")

    p_gui = sub.add_parser("gui", help="Launch the PyWebView desktop application.")
    p_gui.add_argument("project_path", nargs="?", default=None, help="Optional initial project folder.")

    return parser


def _emit_cli_error(err: EufiError, *, as_json: bool, verbose: bool, exc: Exception | None = None) -> None:
    if as_json:
        _print_json({"ok": False, "error": err.message, "error_info": err.to_dict()})
        return
    print(f"[{err.code}] {err.message}", file=sys.stderr)
    if err.probable_cause:
        print(f"  Causa provável: {err.probable_cause}", file=sys.stderr)
    if err.suggested_action:
        print(f"  Próximo passo:  {err.suggested_action}", file=sys.stderr)
    if err.operation_id or err.diagnostic_id:
        print(
            f"  Referência:     op={err.operation_id or '-'} | diag={err.diagnostic_id}",
            file=sys.stderr,
        )
    if verbose:
        if err.details:
            print(f"  Detalhes:       {err.details}", file=sys.stderr)
        if exc is not None:
            traceback.print_exception(type(exc), exc, exc.__traceback__, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    verbose = bool(getattr(args, "verbose", False))
    as_json = bool(getattr(args, "as_json", False))

    try:
        return _dispatch(args)
    except Exception as exc:  # noqa: BLE001
        err = classify_exception(exc, operation_stage=str(getattr(args, "command", "")))
        _emit_cli_error(err, as_json=as_json, verbose=verbose, exc=exc)
        return 2 if err.code in {"INVALID_OPTIONS", "MODULE_INCOMPATIBLE", "COMPATIBILITY_UNKNOWN"} else 1


def _dispatch(args: argparse.Namespace) -> int:
    catalog = ModuleCatalog()
    engine = InstallerEngine(catalog=catalog)

    if args.command == "gui":
        from installer.gui.app import launch_gui

        launch_gui(initial_project=args.project_path)
        return 0

    if args.command == "modules":
        mods = [m.to_dict() for m in catalog.list_modules()]
        if args.as_json:
            _print_json(mods)
        else:
            for m in catalog.list_modules():
                deps = ", ".join(m.dependencies.modules) or "none"
                print(f"- {m.id} (v{m.version}) [{m.trust_level}] — {m.name}: {m.description} (deps: {deps})")
        return 0

    if args.command == "inspect":
        info = detect_project(args.project_path, selected_env=args.env_name)
        if args.as_json:
            _print_json(info.to_dict())
        else:
            print(f"Project:   {info.name} ({info.project_type})")
            print(f"Path:      {info.root_path}")
            print(f"Env:       {info.selected_env or 'N/A'}")
            print(f"Platform:  {info.detected_platform or 'N/A'}")
            print(f"Board:     {info.detected_board or 'N/A'} (family: {info.board_family})")
            print(f"Framework: {info.detected_framework or 'N/A'}")
            print(f"Installed: {', '.join(info.installed_modules) or 'none'}")
        return 0

    if args.command == "diagnose":
        info = detect_project(args.project_path, selected_env=args.env_name)
        report = diagnose_project(info)
        if args.as_json:
            _print_json(report.to_dict())
        else:
            print(f"Compatible: {'YES' if report.compatible else 'NO'}")
            for item in report.items:
                print(f"[{item.severity.upper():7}] {item.title}: {item.message}")
                if item.recommendation:
                    print(f"          -> {item.recommendation}")
        return 0 if report.compatible else 2

    if args.command == "preview":
        opts = _parse_option_overrides(args.opt)
        plan = engine.preview_install(
            args.project_path,
            selected_modules=args.modules,
            options=opts,
            selected_env=args.env_name,
            overwrite_conflicts=args.overwrite_conflicts,
        )
        if args.as_json:
            _print_json(plan.to_dict())
        else:
            print(f"Modules to install: {', '.join(plan.resolved_modules)}")
            if plan.auto_added_dependencies:
                print(f"Auto-added dependencies: {', '.join(plan.auto_added_dependencies)}")
            for a in plan.file_actions:
                print(f"  [{a.action.upper():8}] {a.path} ({a.reason})")
            for w in plan.warnings:
                print(f"  WARNING: {w}")
            for c in plan.conflicts:
                print(f"  CONFLICT: {c.path} — {c.reason}")
        return 0 if plan.can_proceed else 2

    if args.command == "install":
        opts = _parse_option_overrides(args.opt)
        report = engine.install(
            args.project_path,
            selected_modules=args.modules,
            options=opts,
            selected_env=args.env_name,
            overwrite_conflicts=args.overwrite_conflicts,
            run_compile_test=args.compile_test,
        )
        if args.as_json:
            _print_json(report.to_dict())
        else:
            print(f"Install {'SUCCEEDED' if report.success else 'FAILED'} (backup: {report.backup_id or 'none'})")
            print(f"Created: {len(report.created_files)} | Updated: {len(report.updated_files)} | Patched: {len(report.patched_files)} | Skipped: {len(report.skipped_files)}")
            for w in report.warnings:
                print(f"WARNING: {w}")
            for e in report.errors:
                print(f"ERROR: {e}")
        return 0 if report.success else 1

    if args.command == "uninstall":
        report = engine.uninstall(
            args.project_path,
            module_ids=args.modules,
            force_modified=args.force_modified,
        )
        if args.as_json:
            _print_json(report.to_dict())
        else:
            print(f"Uninstall {'SUCCEEDED' if report.success else 'FAILED'} (backup: {report.backup_id or 'none'})")
            print(f"Removed: {len(report.removed_files)} | Updated: {len(report.updated_files)} | Patched: {len(report.patched_files)}")
            for w in report.warnings:
                print(f"WARNING: {w}")
            for e in report.errors:
                print(f"ERROR: {e}")
        return 0 if report.success else 1

    if args.command == "backups":
        records = list_backups(args.project_path)
        if args.as_json:
            _print_json([r.to_dict() for r in records])
        else:
            if not records:
                print("No backups found.")
            for r in records:
                print(f"- {r.backup_id} | {r.created_at} | {r.reason} | {r.file_count} files")
        return 0

    if args.command == "restore":
        rec = restore_backup(args.project_path, args.backup_id)
        if args.as_json:
            _print_json({"ok": True, "restored": rec.to_dict()})
        else:
            print(f"Restored backup '{rec.backup_id}' ({rec.file_count} files).")
        return 0

    if args.command == "prune-backups":
        res = prune_backups(args.project_path, keep_latest=args.keep)
        if args.as_json:
            _print_json({"ok": True, **res})
        else:
            print(
                f"Removed {res['removed_count']} obsolete backup(s), freed {res['freed_bytes']} bytes, {res['remaining_count']} remaining."
            )
        return 0

    if args.command == "doctor":
        rep = run_doctor(project_path=args.project_path)
        if args.as_json:
            _print_json(rep.to_dict())
        else:
            print(f"EUFI Doctor: {'HEALTHY' if rep.healthy else 'ISSUES FOUND'}")
            for chk in rep.checks:
                print(f"  [{chk.status.upper():7}] {chk.name}: {chk.message}")
                if chk.recommendation:
                    print(f"            -> {chk.recommendation}")
        return 0 if rep.healthy else 2

    return 1


if __name__ == "__main__":
    sys.exit(main())
