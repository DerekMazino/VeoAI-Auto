"""Configuración global de rutas del sistema (~/.veoai)."""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_DAILY_ALLOWANCE = 50


def get_veoai_home() -> Path:
    """Retorna el directorio base para credenciales, perfiles y estado del pool."""
    env_home = os.environ.get("VEOAI_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".veoai").resolve()


def get_accounts_pool_path() -> Path:
    """Retorna la ruta del archivo JSON del pool de cuentas."""
    env_pool = os.environ.get("VEOAI_ACCOUNTS_PATH")
    if env_pool:
        return Path(env_pool).expanduser().resolve()
    return get_veoai_home() / "accounts_pool.json"


def get_profiles_dir() -> Path:
    """Retorna el directorio donde se almacenan los perfiles persistentes de Playwright."""
    return get_veoai_home() / "profiles"


def get_credits_history_path() -> Path:
    """Retorna la ruta del historial persistente de consumo de créditos."""
    return get_veoai_home() / "credits_history.jsonl"

