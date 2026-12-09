"""Unified structured error contract and exception classifier (Phase 3A)."""

from __future__ import annotations

import errno
import subprocess
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from installer.core.paths import PathValidationError
from installer.core.security_audit import redact_data, redact_text

# Stable public error codes
PROJECT_NOT_FOUND = "PROJECT_NOT_FOUND"
INVALID_PROJECT_CONFIG = "INVALID_PROJECT_CONFIG"
ENVIRONMENT_NOT_FOUND = "ENVIRONMENT_NOT_FOUND"
BOARD_UNKNOWN = "BOARD_UNKNOWN"
MODULE_INCOMPATIBLE = "MODULE_INCOMPATIBLE"
COMPATIBILITY_UNKNOWN = "COMPATIBILITY_UNKNOWN"
PACKAGE_FILE_MISSING = "PACKAGE_FILE_MISSING"
PACKAGE_CHECKSUM_MISMATCH = "PACKAGE_CHECKSUM_MISMATCH"
PATH_OUTSIDE_ROOT = "PATH_OUTSIDE_ROOT"
FILE_LOCKED = "FILE_LOCKED"
PERMISSION_DENIED = "PERMISSION_DENIED"
DISK_FULL = "DISK_FULL"
BACKUP_FAILED = "BACKUP_FAILED"
RESTORE_FAILED = "RESTORE_FAILED"
PIO_NOT_FOUND = "PIO_NOT_FOUND"
PIO_BUILD_FAILED = "PIO_BUILD_FAILED"
PIO_TIMEOUT = "PIO_TIMEOUT"
PIO_CANCELLED = "PIO_CANCELLED"
SERIAL_PORT_BUSY = "SERIAL_PORT_BUSY"
SERIAL_DEVICE_DISCONNECTED = "SERIAL_DEVICE_DISCONNECTED"
INVALID_OPTIONS = "INVALID_OPTIONS"
STATE_CORRUPTED = "STATE_CORRUPTED"
PATCH_AMBIGUOUS = "PATCH_AMBIGUOUS"
NETWORK_UNAVAILABLE = "NETWORK_UNAVAILABLE"
CONFLICT_DETECTED = "CONFLICT_DETECTED"
UNKNOWN_ERROR = "UNKNOWN_ERROR"

ALL_ERROR_CODES = {
    PROJECT_NOT_FOUND,
    INVALID_PROJECT_CONFIG,
    ENVIRONMENT_NOT_FOUND,
    BOARD_UNKNOWN,
    MODULE_INCOMPATIBLE,
    COMPATIBILITY_UNKNOWN,
    PACKAGE_FILE_MISSING,
    PACKAGE_CHECKSUM_MISMATCH,
    PATH_OUTSIDE_ROOT,
    FILE_LOCKED,
    PERMISSION_DENIED,
    DISK_FULL,
    BACKUP_FAILED,
    RESTORE_FAILED,
    PIO_NOT_FOUND,
    PIO_BUILD_FAILED,
    PIO_TIMEOUT,
    PIO_CANCELLED,
    SERIAL_PORT_BUSY,
    SERIAL_DEVICE_DISCONNECTED,
    INVALID_OPTIONS,
    STATE_CORRUPTED,
    PATCH_AMBIGUOUS,
    NETWORK_UNAVAILABLE,
    CONFLICT_DETECTED,
    UNKNOWN_ERROR,
}


def new_operation_id(operation: str = "op") -> str:
    """Generate a compact, sortable, filesystem-safe operation identifier."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    short = uuid.uuid4().hex[:8]
    safe_op = "".join(c for c in operation.lower() if c.isalnum() or c in {"-", "_"})[:16] or "op"
    return f"{safe_op}-{stamp}-{short}"


def new_diagnostic_id() -> str:
    """Generate a short diagnostic correlation ID for support & logs."""
    return f"diag-{uuid.uuid4().hex[:10]}"


@dataclass
class EufiError:
    """Structured error object shared across Engine, CLI, GUI, and Logs."""

    code: str
    category: str
    severity: str  # "error" | "warning" | "critical"
    message: str
    details: str = ""
    probable_cause: str = ""
    suggested_action: str = ""
    recoverable: bool = False
    retryable: bool = False
    operation_stage: str = ""
    affected_path: str = ""
    mutated_project: bool = False
    operation_id: str = ""
    diagnostic_id: str = ""

    def __post_init__(self) -> None:
        if not self.diagnostic_id:
            self.diagnostic_id = new_diagnostic_id()
        self.message = redact_text(self.message)
        self.details = redact_text(self.details)
        self.probable_cause = redact_text(self.probable_cause)
        self.suggested_action = redact_text(self.suggested_action)

    def to_dict(self) -> dict[str, Any]:
        return redact_data(asdict(self))


class EufiException(Exception):
    """Exception carrying a structured EufiError payload."""

    def __init__(self, error: EufiError) -> None:
        super().__init__(error.message)
        self.error = error


def classify_exception(
    exc: Exception,
    *,
    operation_stage: str = "",
    affected_path: str = "",
    mutated_project: bool = False,
    operation_id: str = "",
) -> EufiError:
    """Translate any Python or domain exception into a stable structured EufiError."""
    if isinstance(exc, EufiException):
        err = exc.error
        if operation_stage and not err.operation_stage:
            err.operation_stage = operation_stage
        if affected_path and not err.affected_path:
            err.affected_path = affected_path
        if operation_id and not err.operation_id:
            err.operation_id = operation_id
        return err

    raw_msg = redact_text(str(exc))

    if isinstance(exc, PathValidationError):
        return EufiError(
            code=PATH_OUTSIDE_ROOT,
            category="security",
            severity="critical",
            message="Caminho fora da raiz autorizada foi bloqueado por segurança.",
            details=raw_msg,
            probable_cause="Um manifesto, estado persistido ou arquivo ZIP referencia um caminho absoluto, symlink externo ou '..'.",
            suggested_action="Revise o pacote/backup antes de prosseguir; nenhuma alteração externa foi feita.",
            recoverable=False,
            retryable=False,
            operation_stage=operation_stage,
            affected_path=affected_path,
            mutated_project=mutated_project,
            operation_id=operation_id,
        )

    # Check StateError by attribute/class name to avoid circular imports
    if exc.__class__.__name__ == "StateError":
        return EufiError(
            code=STATE_CORRUPTED,
            category="state",
            severity="error",
            message="O arquivo de estado .eufi/state.json está corrompido ou incompatível.",
            details=raw_msg,
            probable_cause="Escrita interrompida anteriormente ou edição manual inválida em .eufi/state.json.",
            suggested_action="Restaure um backup válido via 'eufi backups' / 'eufi restore' ou inspecione .eufi/state.json antes de tentar novamente.",
            recoverable=True,
            retryable=False,
            operation_stage=operation_stage or "state",
            affected_path=affected_path or ".eufi/state.json",
            mutated_project=mutated_project,
            operation_id=operation_id,
        )

    if isinstance(exc, subprocess.TimeoutExpired) or isinstance(exc, TimeoutError):
        return EufiError(
            code=PIO_TIMEOUT,
            category="toolchain",
            severity="error",
            message="A operação excedeu o tempo limite configurado.",
            details=raw_msg,
            probable_cause="O PlatformIO demorou para baixar pacotes/compilar ou um processo externo travou.",
            suggested_action="Verifique sua conexão de rede, feche processos PlatformIO presos e tente novamente.",
            recoverable=True,
            retryable=True,
            operation_stage=operation_stage or "build",
            affected_path=affected_path,
            mutated_project=mutated_project,
            operation_id=operation_id,
        )

    if isinstance(exc, FileNotFoundError):
        if operation_stage == "restore":
            return EufiError(
                code=RESTORE_FAILED,
                category="backup",
                severity="error",
                message="Backup solicitado não foi encontrado para restauração.",
                details=raw_msg,
                probable_cause="O ID do backup informado não existe ou o arquivo ZIP foi removido.",
                suggested_action="Liste os backups disponíveis em 'eufi backups' ou na aba Backups.",
                recoverable=False,
                retryable=False,
                operation_stage=operation_stage,
                affected_path=affected_path or redact_text(str(getattr(exc, "filename", "") or "")),
                mutated_project=mutated_project,
                operation_id=operation_id,
            )
        if operation_stage == "backup":
            return EufiError(
                code=BACKUP_FAILED,
                category="backup",
                severity="error",
                message="Arquivo de backup não encontrado.",
                details=raw_msg,
                probable_cause="O backup informado não existe ou já foi removido.",
                suggested_action="Atualize a lista de backups antes de repetir a operação.",
                recoverable=False,
                retryable=False,
                operation_stage=operation_stage,
                affected_path=affected_path or redact_text(str(getattr(exc, "filename", "") or "")),
                mutated_project=mutated_project,
                operation_id=operation_id,
            )
        is_project = operation_stage in {"detect", "inspect", "diagnose", "analyze"}
        return EufiError(
            code=PROJECT_NOT_FOUND if is_project else PACKAGE_FILE_MISSING,
            category="project" if is_project else "package",
            severity="error",
            message="Diretório ou arquivo esperado não foi encontrado."
            if is_project
            else "Arquivo necessário não foi encontrado.",
            details=raw_msg,
            probable_cause="O caminho informado não existe, foi movido ou o pacote está incompleto.",
            suggested_action="Verifique se a pasta do projeto e os arquivos do catálogo existem e tente novamente.",
            recoverable=False,
            retryable=True,
            operation_stage=operation_stage,
            affected_path=affected_path or redact_text(str(getattr(exc, "filename", "") or "")),
            mutated_project=mutated_project,
            operation_id=operation_id,
        )

    if isinstance(exc, PermissionError):
        winerr = getattr(exc, "winerror", None)
        is_lock = winerr in {32, 33} or "being used by another process" in raw_msg.lower()
        return EufiError(
            code=FILE_LOCKED if is_lock else PERMISSION_DENIED,
            category="filesystem",
            severity="error",
            message="Arquivo bloqueado por outro processo."
            if is_lock
            else "Permissão negada ao acessar arquivo ou diretório.",
            details=raw_msg,
            probable_cause="O arquivo está aberto em outro editor/monitor serial ou o usuário não tem permissão de escrita.",
            suggested_action="Feche editores, monitores seriais ou terminais usando o arquivo e tente novamente.",
            recoverable=True,
            retryable=True,
            operation_stage=operation_stage,
            affected_path=affected_path or redact_text(str(getattr(exc, "filename", "") or "")),
            mutated_project=mutated_project,
            operation_id=operation_id,
        )

    if isinstance(exc, OSError):
        err_no = getattr(exc, "errno", None)
        if err_no == errno.ENOSPC or "no space left" in raw_msg.lower():
            return EufiError(
                code=DISK_FULL,
                category="filesystem",
                severity="critical",
                message="Espaço em disco insuficiente para concluir a operação.",
                details=raw_msg,
                probable_cause="O volume de destino atingiu 100% de ocupação durante backup ou escrita.",
                suggested_action="Libere espaço em disco e execute a operação novamente.",
                recoverable=True,
                retryable=True,
                operation_stage=operation_stage,
                affected_path=affected_path,
                mutated_project=mutated_project,
                operation_id=operation_id,
            )

    if isinstance(exc, (ValueError, KeyError)):
        lower = raw_msg.lower()
        if "backup" in lower and operation_stage == "restore":
            code = RESTORE_FAILED
            cat = "backup"
        elif "backup" in lower and operation_stage == "backup":
            code = BACKUP_FAILED
            cat = "backup"
        else:
            code = INVALID_OPTIONS
            cat = "project"
        return EufiError(
            code=code,
            category=cat,
            severity="error",
            message="Parâmetro ou configuração inválida.",
            details=raw_msg,
            probable_cause="Um valor de opção, módulo, ambiente ou backup informado não é válido.",
            suggested_action="Revise os argumentos informados e tente novamente.",
            recoverable=False,
            retryable=False,
            operation_stage=operation_stage,
            affected_path=affected_path,
            mutated_project=mutated_project,
            operation_id=operation_id,
        )

    return EufiError(
        code=UNKNOWN_ERROR,
        category="internal",
        severity="error",
        message="Erro inesperado durante a execução da operação.",
        details=f"{exc.__class__.__name__}: {raw_msg}",
        probable_cause="Falha não classificada no ambiente ou na operação solicitada.",
        suggested_action="Consulte o log da operação em .eufi/logs ou execute com --verbose para diagnóstico.",
        recoverable=False,
        retryable=False,
        operation_stage=operation_stage,
        affected_path=affected_path,
        mutated_project=mutated_project,
        operation_id=operation_id,
    )
