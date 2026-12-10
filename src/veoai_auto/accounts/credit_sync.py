"""Sincronización y validación diaria en vivo de créditos de Google Flow."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Callable, List, Optional

from veoai_auto.accounts.pool import AccountPoolManager
from veoai_auto.core.models import AccountStatus
from veoai_auto.flow.adapter import FlowAdapter, FlowAuthRequiredError


@dataclass
class AccountSyncOutcome:
    """Resultado individual de consultar el saldo de una cuenta en Google Flow."""

    account_id: str
    email: str
    plan: str
    previous_credits: int
    current_credits: int
    status: str
    synced: bool
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "account_id": self.account_id,
            "email": self.email,
            "plan": self.plan,
            "previous_credits": self.previous_credits,
            "current_credits": self.current_credits,
            "status": self.status,
            "synced": self.synced,
            "error": self.error,
        }


@dataclass
class DailyCreditCheckResult:
    """Resumen de la validación diaria de créditos del pool."""

    executed: bool
    forced: bool
    check_date: str
    outcomes: List[AccountSyncOutcome] = field(default_factory=list)
    total_available_credits: int = 0

    def to_dict(self) -> dict:
        return {
            "executed": self.executed,
            "forced": self.forced,
            "check_date": self.check_date,
            "total_available_credits": self.total_available_credits,
            "outcomes": [o.to_dict() for o in self.outcomes],
        }


def run_daily_credit_check(
    manager: AccountPoolManager,
    *,
    force: bool = False,
    alias: Optional[str] = None,
    headless: bool = True,
    adapter: Optional[FlowAdapter] = None,
    today_local: Optional[date] = None,
    on_progress: Optional[Callable[[str], None]] = None,
) -> DailyCreditCheckResult:
    """Valida en vivo los créditos de cada cuenta activa/agotada del pool.

    - Si ``force=False`` y ``alias is None``, solo se ejecuta si en la fecha local
      actual aún no se ha ejecutado la validación diaria.
    - Si ``force=True`` (o se indica un ``alias``), se ejecuta siempre.
    - Excluye cuentas en estado ``DISABLED``.
    """
    target_date = today_local or datetime.now().astimezone().date()
    date_str = target_date.isoformat()

    if not force and alias is None and not manager.needs_daily_credit_check(today_local=target_date):
        return DailyCreditCheckResult(
            executed=False,
            forced=False,
            check_date=date_str,
            outcomes=[],
            total_available_credits=manager.total_available_credits(),
        )

    accounts = manager.list_accounts()
    if alias:
        accounts = [a for a in accounts if a.account_id == alias]
    checkable = [a for a in accounts if a.status != AccountStatus.DISABLED]

    if not checkable:
        return DailyCreditCheckResult(
            executed=False,
            forced=force,
            check_date=date_str,
            outcomes=[],
            total_available_credits=manager.total_available_credits(),
        )

    owns_adapter = adapter is None
    if adapter is None:
        from veoai_auto.flow.playwright_flow import PlaywrightFlowAdapter

        flow_adapter: FlowAdapter = PlaywrightFlowAdapter(headless=headless)
    else:
        flow_adapter = adapter

    outcomes: List[AccountSyncOutcome] = []
    try:
        for idx, acc in enumerate(checkable, start=1):
            if on_progress:
                on_progress(
                    f"Consultando créditos [{idx}/{len(checkable)}]: "
                    f"{acc.account_id} ({acc.email or 'sin correo'})..."
                )
            prev_credits = acc.credits_remaining
            try:
                session = flow_adapter.open_session(acc, headless=headless)
                real_credits = session.sync_credits()
                if real_credits is not None:
                    updated = manager.update_synced_balance(acc.account_id, real_credits)
                    outcomes.append(
                        AccountSyncOutcome(
                            account_id=updated.account_id,
                            email=updated.email,
                            plan=updated.plan.value,
                            previous_credits=prev_credits,
                            current_credits=updated.credits_remaining,
                            status=updated.status.value,
                            synced=True,
                        )
                    )
                else:
                    outcomes.append(
                        AccountSyncOutcome(
                            account_id=acc.account_id,
                            email=acc.email,
                            plan=acc.plan.value,
                            previous_credits=prev_credits,
                            current_credits=acc.credits_remaining,
                            status=acc.status.value,
                            synced=False,
                            error="No se pudo leer el saldo de créditos en Google Flow.",
                        )
                    )
            except FlowAuthRequiredError as exc:
                updated = manager.mark_needs_auth(acc.account_id)
                outcomes.append(
                    AccountSyncOutcome(
                        account_id=updated.account_id,
                        email=updated.email,
                        plan=updated.plan.value,
                        previous_credits=prev_credits,
                        current_credits=updated.credits_remaining,
                        status=updated.status.value,
                        synced=False,
                        error=f"Requiere autenticación: {exc}",
                    )
                )
            except Exception as exc:
                outcomes.append(
                    AccountSyncOutcome(
                        account_id=acc.account_id,
                        email=acc.email,
                        plan=acc.plan.value,
                        previous_credits=prev_credits,
                        current_credits=acc.credits_remaining,
                        status=acc.status.value,
                        synced=False,
                        error=str(exc),
                    )
                )
            finally:
                flow_adapter.close_all()
    finally:
        if owns_adapter:
            flow_adapter.close_all()

    if alias is None:
        manager.mark_daily_credit_check_completed(today_local=target_date)

    return DailyCreditCheckResult(
        executed=True,
        forced=force,
        check_date=date_str,
        outcomes=outcomes,
        total_available_credits=manager.total_available_credits(),
    )

