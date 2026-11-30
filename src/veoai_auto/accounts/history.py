"""Historial persistente de consumo de créditos (`credits_history.jsonl`) y reportes."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from filelock import FileLock

from veoai_auto.core.config import get_credits_history_path
from veoai_auto.core.models import CreditHistoryEntry


def append_credit_history(
    entry: CreditHistoryEntry,
    history_path: Optional[Path] = None,
) -> None:
    """Agrega una línea JSON al historial de consumo de forma segura."""
    target = (history_path or get_credits_history_path()).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(f"{target}.lock", timeout=10)
    with lock:
        with target.open("a", encoding="utf-8") as handle:
            handle.write(entry.model_dump_json() + "\n")


def load_credit_history(
    history_path: Optional[Path] = None,
    account_id: Optional[str] = None,
    project: Optional[str] = None,
) -> List[CreditHistoryEntry]:
    """Lee el historial de consumo filtrando opcionalmente por cuenta o proyecto."""
    target = (history_path or get_credits_history_path()).expanduser().resolve()
    if not target.exists():
        return []
    entries: List[CreditHistoryEntry] = []
    for line in target.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = CreditHistoryEntry.model_validate(json.loads(line))
        if account_id and item.account_id != account_id:
            continue
        if project and item.project != project:
            continue
        entries.append(item)
    return entries


def summarize_credit_history(entries: List[CreditHistoryEntry]) -> Dict[str, Any]:
    """Calcula totales, promedio por solicitud, regeneraciones y desglose por cuenta."""
    total_requests = len(entries)
    total_spent = sum(e.credits_spent for e in entries)
    regenerations = sum(1 for e in entries if e.is_regeneration)
    by_account: Dict[str, Dict[str, int]] = defaultdict(lambda: {"requests": 0, "spent": 0})
    by_operation: Dict[str, Dict[str, int]] = defaultdict(lambda: {"requests": 0, "spent": 0})

    for e in entries:
        by_account[e.account_id]["requests"] += 1
        by_account[e.account_id]["spent"] += e.credits_spent
        by_operation[e.operation]["requests"] += 1
        by_operation[e.operation]["spent"] += e.credits_spent

    return {
        "total_requests": total_requests,
        "total_credits_spent": total_spent,
        "average_per_request": round(total_spent / total_requests, 2) if total_requests else 0.0,
        "regenerations": regenerations,
        "by_account": dict(by_account),
        "by_operation": dict(by_operation),
    }

