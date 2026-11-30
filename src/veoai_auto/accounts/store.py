"""Persistencia atómica del pool de cuentas protegida con filelock."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Optional

from filelock import FileLock

from veoai_auto.core.config import get_accounts_pool_path
from veoai_auto.core.models import AccountsPool


class AccountPoolStore:
    """Gestiona lectura y escritura segura de accounts_pool.json."""

    def __init__(self, pool_path: Optional[Path] = None) -> None:
        self.pool_path = (pool_path or get_accounts_pool_path()).expanduser().resolve()
        self.lock_path = Path(f"{self.pool_path}.lock")

    def lock(self) -> FileLock:
        """Retorna el lock de archivo para operaciones atómicas."""
        self.pool_path.parent.mkdir(parents=True, exist_ok=True)
        return FileLock(str(self.lock_path), timeout=15)

    def load(self) -> AccountsPool:
        """Carga el pool desde disco o crea uno vacío si no existe."""
        if not self.pool_path.exists():
            return AccountsPool()
        raw = json.loads(self.pool_path.read_text(encoding="utf-8"))
        return AccountsPool.model_validate(raw)

    def save(self, pool: AccountsPool) -> None:
        """Guarda el pool de forma atómica usando archivo temporal + os.replace."""
        self.pool_path.parent.mkdir(parents=True, exist_ok=True)
        payload = pool.model_dump(mode="json")
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.pool_path.parent),
            prefix=".accounts_pool_",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
            os.replace(tmp_name, self.pool_path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

