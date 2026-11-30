"""Excepciones tipadas y códigos de salida del CLI."""

from __future__ import annotations

from enum import IntEnum


class ExitCode(IntEnum):
    """Códigos de salida diferenciados según SPEC-01."""

    SUCCESS = 0
    VALIDATION_ERROR = 1
    ALL_ACCOUNTS_EXHAUSTED = 2
    ALL_ACCOUNTS_NEED_AUTH = 3
    EXECUTION_ERROR = 4


class VeoAIError(Exception):
    """Excepción base con código de salida asociado."""

    exit_code: ExitCode = ExitCode.EXECUTION_ERROR

    def __init__(self, message: str, exit_code: ExitCode | None = None) -> None:
        super().__init__(message)
        if exit_code is not None:
            self.exit_code = exit_code


class ValidationError(VeoAIError):
    """Error de validación de argumentos, rutas o insumos."""

    exit_code = ExitCode.VALIDATION_ERROR


class AllAccountsExhaustedError(VeoAIError):
    """Todas las cuentas del pool agotaron sus créditos diarios."""

    exit_code = ExitCode.ALL_ACCOUNTS_EXHAUSTED


class AllAccountsNeedAuthError(VeoAIError):
    """Todas las cuentas disponibles requieren reautenticación."""

    exit_code = ExitCode.ALL_ACCOUNTS_NEED_AUTH


class FlowExecutionError(VeoAIError):
    """Error durante la ejecución remota en Google Flow."""

    exit_code = ExitCode.EXECUTION_ERROR


class ExternalToolError(VeoAIError):
    """Error o ausencia de herramienta externa (ej. ffmpeg/ffprobe)."""

    exit_code = ExitCode.EXECUTION_ERROR

