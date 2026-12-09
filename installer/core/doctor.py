"""Environment and project health check (`eufi doctor`) (Phase 5A)."""

from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from installer import __version__ as INSTALLER_VERSION
from installer.core.backup import list_backups
from installer.core.catalog import ModuleCatalog
from installer.core.engine import inspect_project_state
from installer.core.journal import find_incomplete_operations
from installer.core.platformio_runner import clean_subprocess_env, find_pio_executable


@dataclass
class DoctorCheck:
    """Single health check finding."""

    id: str
    name: str
    status: str  # "ok" | "warning" | "error" | "info"
    message: str
    details: str = ""
    recommendation: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DoctorReport:
    """Aggregated environment & optional project health report."""

    healthy: bool
    checked_at: str
    environment: dict[str, Any] = field(default_factory=dict)
    checks: list[DoctorCheck] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "healthy": self.healthy,
            "checked_at": self.checked_at,
            "environment": dict(self.environment),
            "checks": [c.to_dict() for c in self.checks],
        }


def _probe_pio_version(pio_path: str, timeout_seconds: int = 5) -> str:
    try:
        kwargs: dict[str, Any] = {}
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run(
            [pio_path, "--version"],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            env=clean_subprocess_env(),
            **kwargs,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def run_doctor(
    project_path: str | Path | None = None,
    *,
    check_pio_version: bool = True,
) -> DoctorReport:
    """Run environment, toolchain, catalog, disk, and optional project health checks."""
    checks: list[DoctorCheck] = []
    now = datetime.now(timezone.utc).isoformat()
    py_ver = sys.version_info

    # 1. Python version
    if py_ver >= (3, 10):
        checks.append(
            DoctorCheck(
                id="python_runtime",
                name="Python Runtime",
                status="ok",
                message=f"Python {py_ver.major}.{py_ver.minor}.{py_ver.micro} suportado.",
                details=sys.executable,
            )
        )
    else:
        checks.append(
            DoctorCheck(
                id="python_runtime",
                name="Python Runtime",
                status="error",
                message=f"Python {py_ver.major}.{py_ver.minor} abaixo do mínimo suportado (3.10+).",
                recommendation="Atualize o Python para 3.10 ou superior.",
            )
        )

    # 2. PlatformIO CLI
    pio_path = find_pio_executable()
    pio_ver = ""
    if pio_path:
        pio_ver = _probe_pio_version(pio_path) if check_pio_version else ""
        checks.append(
            DoctorCheck(
                id="platformio_cli",
                name="PlatformIO CLI",
                status="ok",
                message=f"PlatformIO encontrado{f' ({pio_ver})' if pio_ver else ''}.",
                details=pio_path,
            )
        )
    else:
        checks.append(
            DoctorCheck(
                id="platformio_cli",
                name="PlatformIO CLI",
                status="warning",
                message="PlatformIO CLI não encontrado no PATH ou em ~/.platformio.",
                recommendation="Instale o PlatformIO Core para habilitar compilação de teste, upload e resolução avançada de platformio.ini.",
            )
        )

    # 3. Official module catalog integrity
    try:
        catalog = ModuleCatalog()
        mods = catalog.list_modules()
        unverified = [m.id for m in mods if not m.verified]
        if not mods:
            checks.append(
                DoctorCheck(
                    id="catalog_integrity",
                    name="Catálogo de Módulos",
                    status="error",
                    message="Nenhum módulo encontrado no catálogo.",
                    recommendation="Verifique a pasta packages/ da instalação do EUFI.",
                )
            )
        elif unverified:
            checks.append(
                DoctorCheck(
                    id="catalog_integrity",
                    name="Catálogo de Módulos",
                    status="warning",
                    message=f"{len(mods)} módulos carregados, mas {len(unverified)} não verificado(s): {', '.join(unverified)}.",
                    recommendation="Verifique os checksums e arquivos dos módulos listados.",
                )
            )
        else:
            checks.append(
                DoctorCheck(
                    id="catalog_integrity",
                    name="Catálogo de Módulos",
                    status="ok",
                    message=f"{len(mods)} módulos oficiais verificados com sucesso.",
                )
            )
    except Exception as exc:  # noqa: BLE001
        checks.append(
            DoctorCheck(
                id="catalog_integrity",
                name="Catálogo de Módulos",
                status="error",
                message=f"Falha ao carregar catálogo: {exc}",
                recommendation="Verifique a integridade da pasta packages/.",
            )
        )

    # 4. Optional Python UI & Serial dependencies
    has_serial = importlib.util.find_spec("serial") is not None
    checks.append(
        DoctorCheck(
            id="dep_pyserial",
            name="Monitor Serial (pyserial)",
            status="ok" if has_serial else "warning",
            message="pyserial disponível." if has_serial else "pyserial não instalado.",
            recommendation="" if has_serial else "Instale com 'pip install pyserial' para listar portas COM e abrir o monitor serial.",
        )
    )
    has_webview = importlib.util.find_spec("webview") is not None
    checks.append(
        DoctorCheck(
            id="dep_pywebview",
            name="Interface Desktop (pywebview)",
            status="ok" if has_webview else "info",
            message="pywebview disponível." if has_webview else "pywebview não instalado (CLI continua funcional).",
            recommendation="" if has_webview else "Instale com 'pip install pywebview' para usar o comando 'eufi gui'.",
        )
    )

    # 5. Free disk space
    disk_target = Path(project_path).resolve() if project_path and Path(project_path).exists() else Path.cwd()
    try:
        usage = shutil.disk_usage(disk_target)
        free_mb = usage.free // (1024 * 1024)
        if free_mb < 100:
            checks.append(
                DoctorCheck(
                    id="disk_space",
                    name="Espaço em Disco",
                    status="error",
                    message=f"Espaço livre crítico: {free_mb} MB.",
                    recommendation="Libere pelo menos 500 MB antes de criar backups ou compilar firmware.",
                )
            )
        elif free_mb < 500:
            checks.append(
                DoctorCheck(
                    id="disk_space",
                    name="Espaço em Disco",
                    status="warning",
                    message=f"Espaço livre baixo: {free_mb} MB.",
                    recommendation="Recomenda-se manter pelo menos 500 MB livres para builds PlatformIO.",
                )
            )
        else:
            checks.append(
                DoctorCheck(
                    id="disk_space",
                    name="Espaço em Disco",
                    status="ok",
                    message=f"{free_mb} MB livres disponíveis.",
                )
            )
    except OSError as exc:
        checks.append(
            DoctorCheck(
                id="disk_space",
                name="Espaço em Disco",
                status="warning",
                message=f"Não foi possível consultar espaço em disco: {exc}",
            )
        )

    # 6. Optional target project health checks
    if project_path is not None:
        root = Path(project_path).resolve()
        if not root.is_dir():
            checks.append(
                DoctorCheck(
                    id="project_dir",
                    name="Diretório do Projeto",
                    status="error",
                    message=f"Diretório não encontrado: {root}",
                    recommendation="Informe o caminho correto da pasta raiz do projeto ESP32.",
                )
            )
        else:
            checks.append(
                DoctorCheck(
                    id="project_dir",
                    name="Diretório do Projeto",
                    status="ok",
                    message=f"Projeto localizado em {root.name}.",
                    details=str(root),
                )
            )
            # State inspection
            st_insp = inspect_project_state(root)
            if st_insp.status in {"missing", "valid", "migrated"}:
                checks.append(
                    DoctorCheck(
                        id="project_state",
                        name="Estado Persistido (.eufi/state.json)",
                        status="ok",
                        message=f"Estado '{st_insp.status}' (schema v{st_insp.schema_version or 1}).",
                    )
                )
            else:
                checks.append(
                    DoctorCheck(
                        id="project_state",
                        name="Estado Persistido (.eufi/state.json)",
                        status="error",
                        message=f"Estado '{st_insp.status}': {st_insp.error}",
                        recommendation="Restaure um backup válido via 'eufi restore' antes de modificar o projeto.",
                    )
                )

            # Incomplete operations
            inc_ops = find_incomplete_operations(root)
            if inc_ops:
                checks.append(
                    DoctorCheck(
                        id="incomplete_operations",
                        name="Operações Interrompidas",
                        status="warning",
                        message=f"{len(inc_ops)} operação(ões) incompleta(s) detectada(s) em .eufi/operations/ (mais recente: {inc_ops[0].operation_id}).",
                        recommendation="Verifique os arquivos do projeto ou restaure o backup pré-operação.",
                    )
                )
            else:
                checks.append(
                    DoctorCheck(
                        id="incomplete_operations",
                        name="Operações Interrompidas",
                        status="ok",
                        message="Nenhuma operação interrompida pendente.",
                    )
                )

            # Backups summary
            bks = list_backups(root)
            checks.append(
                DoctorCheck(
                    id="project_backups",
                    name="Backups do Projeto",
                    status="info",
                    message=f"{len(bks)} backup(s) disponível(is) em .eufi/backups.",
                )
            )

    healthy = all(c.status != "error" for c in checks)
    return DoctorReport(
        healthy=healthy,
        checked_at=now,
        environment={
            "installer_version": INSTALLER_VERSION,
            "python_version": f"{py_ver.major}.{py_ver.minor}.{py_ver.micro}",
            "platform": platform.platform(),
            "pio_path": pio_path or "",
            "pio_version": pio_ver,
        },
        checks=checks,
    )
