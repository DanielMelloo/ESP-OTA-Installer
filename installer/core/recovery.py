"""Safe, deterministic automatic recovery policy and bounded transient retry helper (Phase 3B)."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, TypeVar

from installer.models.errors import (
    BACKUP_FAILED,
    COMPATIBILITY_UNKNOWN,
    CONFLICT_DETECTED,
    DISK_FULL,
    EufiError,
    FILE_LOCKED,
    INVALID_OPTIONS,
    MODULE_INCOMPATIBLE,
    PACKAGE_CHECKSUM_MISMATCH,
    PATH_OUTSIDE_ROOT,
    PERMISSION_DENIED,
    PIO_BUILD_FAILED,
    PIO_TIMEOUT,
    RESTORE_FAILED,
    SERIAL_PORT_BUSY,
    STATE_CORRUPTED,
)

T = TypeVar("T")

# Only strictly reversible, non-destructive recoveries may execute automatically.
_SAFE_AUTO_RECOVERY: dict[str, tuple[str, str]] = {
    SERIAL_PORT_BUSY: (
        "release_internal_serial_monitor",
        "Liberar a conexão interna do monitor serial do EUFI antes do upload (nunca encerra processos externos).",
    ),
    FILE_LOCKED: (
        "retry_transient_lock",
        "Repetir brevemente (até 2 tentativas curtas) caso o arquivo esteja em verificação momentânea pelo sistema.",
    ),
}

# Failures that MUST NEVER be silently bypassed or auto-fixed.
_MANUAL_ONLY_GUIDANCE: dict[str, str] = {
    PATH_OUTSIDE_ROOT: "Operação bloqueada por segurança. Inspecione o manifesto, estado ou backup antes de prosseguir.",
    MODULE_INCOMPATIBLE: "Ajuste a placa/framework/partição ou remova o módulo incompatível da seleção.",
    COMPATIBILITY_UNKNOWN: "Confirme placa, flash e partições ou use modo avançado com compilação de verificação.",
    CONFLICT_DETECTED: "Revise os arquivos em conflito no preview antes de autorizar sobrescrita.",
    STATE_CORRUPTED: "Restaure um backup válido via aba Backups ou 'eufi restore' sem sobrescrever o estado atual.",
    DISK_FULL: "Libere espaço em disco e tente novamente.",
    PERMISSION_DENIED: "Ajuste as permissões do diretório/arquivo ou feche aplicativos que bloqueiam escrita.",
    BACKUP_FAILED: "Nenhuma alteração foi aplicada ao projeto. Resolva o problema de disco/permissão antes de instalar.",
    RESTORE_FAILED: "Verifique a integridade do backup ZIP e o snapshot pré-restauração em .eufi/backups.",
    PACKAGE_CHECKSUM_MISMATCH: "O pacote foi modificado ou corrompido. Reobtenha o pacote oficial antes de instalar.",
    PIO_BUILD_FAILED: "Analise o log de compilação do PlatformIO; se desejar reverter, restaure o backup pré-instalação.",
    PIO_TIMEOUT: "Verifique conexão/processos PlatformIO e execute novamente manualmente.",
    INVALID_OPTIONS: "Corrija os parâmetros ou nomes de módulos/ambientes informados.",
}


@dataclass
class RecoveryDecision:
    """Explicit classification of whether an error permits automatic recovery."""

    error_code: str
    auto_allowed: bool
    action_id: str
    description: str
    user_guidance: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate_recovery(error: EufiError) -> RecoveryDecision:
    """Decide whether an error may trigger a safe automatic recovery or requires user action."""
    if error.code in _SAFE_AUTO_RECOVERY:
        action_id, desc = _SAFE_AUTO_RECOVERY[error.code]
        return RecoveryDecision(
            error_code=error.code,
            auto_allowed=True,
            action_id=action_id,
            description=desc,
            user_guidance=error.suggested_action or desc,
        )

    guidance = (
        error.suggested_action
        or _MANUAL_ONLY_GUIDANCE.get(error.code)
        or "Consulte o log da operação em .eufi/logs antes de tentar novamente."
    )
    return RecoveryDecision(
        error_code=error.code,
        auto_allowed=False,
        action_id="manual_intervention",
        description="Recuperação automática desabilitada para evitar alterações destrutivas ou silenciosas.",
        user_guidance=guidance,
    )


def run_with_safe_retry(
    fn: Callable[[], T],
    *,
    max_attempts: int = 3,
    delay_seconds: float = 0.05,
    is_transient: Callable[[Exception], bool] | None = None,
) -> tuple[T, int]:
    """Execute `fn` with bounded retry ONLY for transient lock errors.

    Returns (result, attempts_used). Raises immediately on non-transient errors.
    """
    attempts = 0
    limit = max(1, int(max_attempts))

    def _default_transient(exc: Exception) -> bool:
        if isinstance(exc, PermissionError):
            winerr = getattr(exc, "winerror", None)
            msg = str(exc).lower()
            return winerr in {32, 33} or "being used by another process" in msg
        return False

    checker = is_transient or _default_transient
    while True:
        attempts += 1
        try:
            return fn(), attempts
        except Exception as exc:  # noqa: BLE001
            if attempts >= limit or not checker(exc):
                raise
            if delay_seconds > 0:
                time.sleep(delay_seconds)
