"""Ejecutor con failover automático multi-cuenta sobre el pool y Google Flow."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional, TypeVar

from veoai_auto.accounts.history import append_credit_history
from veoai_auto.accounts.pool import AccountPoolManager
from veoai_auto.core.errors import (
    AllAccountsExhaustedError,
    AllAccountsNeedAuthError,
)
from veoai_auto.core.models import AccountRecord, CreditHistoryEntry
from veoai_auto.flow.adapter import (
    FlowAdapter,
    FlowAuthRequiredError,
    FlowExecutionError,
    FlowQuotaExhaustedError,
    FlowRateLimitError,
    FlowSession,
)

T = TypeVar("T")


class FlowFailoverExecutor:
    """Orquesta operaciones en Google Flow rotando de cuenta ante agotamiento o errores."""

    def __init__(
        self,
        pool_manager: AccountPoolManager,
        flow_adapter: FlowAdapter,
        headless: bool = True,
        allow_reserved: bool = False,
        prefer_reserved: bool = False,
        require_reserved: bool = False,
        approval_callback: Optional[Callable[[AccountRecord], bool]] = None,
    ) -> None:
        self.pool = pool_manager
        self.adapter = flow_adapter
        self.headless = headless
        self.allow_reserved = allow_reserved
        self.prefer_reserved = prefer_reserved
        self.require_reserved = require_reserved
        self.approval_callback = approval_callback

    def _approve_and_remember(self, account: AccountRecord) -> bool:
        if self.approval_callback is not None and self.approval_callback(account):
            self.allow_reserved = True
            return True
        return False

    def execute(
        self,
        operation: Callable[[FlowSession, AccountRecord], T],
        estimated_credits: int = 1,
        max_rotations: int = 20,
        operation_name: str = "generation",
        model_name: str = "",
        project_name: str = "",
        is_regeneration: bool = False,
    ) -> T:
        """Ejecuta `operation` rotando automáticamente si la cuenta falla o agota saldo."""
        last_error: Optional[Exception] = None
        skipped_music_auth: set[str] = set()

        for _ in range(max_rotations):
            try:
                account = self.pool.acquire_account(
                    min_credits=estimated_credits,
                    allow_reserved=self.allow_reserved,
                    prefer_reserved=self.prefer_reserved,
                    require_reserved=self.require_reserved,
                    approval_callback=self._approve_and_remember if self.approval_callback else None,
                )
            except AllAccountsExhaustedError:
                if isinstance(last_error, FlowAuthRequiredError):
                    raise AllAccountsNeedAuthError(
                        f"No hay cuentas autenticadas disponibles: {last_error}"
                    ) from last_error
                raise
            if operation_name == "music" and account.account_id in skipped_music_auth:
                if isinstance(last_error, FlowAuthRequiredError):
                    raise AllAccountsNeedAuthError(
                        f"No hay cuentas autenticadas disponibles: {last_error}"
                    ) from last_error
                break
            session = self.adapter.open_session(account, headless=self.headless)

            try:
                live_credits: Optional[int] = None
                if operation_name != "music":
                    live_credits = session.sync_credits()
                    if live_credits is not None:
                        self.pool.record_consumption(
                            account.account_id,
                            credits_used=0,
                            synced_balance=live_credits,
                        )
                        if live_credits < estimated_credits:
                            if live_credits == 0:
                                self.pool.mark_exhausted(account.account_id)
                            continue

                result = operation(session, account)

                credits_before = getattr(result, "credits_before", None)
                if credits_before is None:
                    credits_before = live_credits if live_credits is not None else account.credits_remaining

                synced_after = getattr(result, "credits_after", None)
                if synced_after is None:
                    synced_after = session.sync_credits()

                spent = getattr(result, "credits_spent", None)
                if spent is None:
                    if synced_after is not None and credits_before is not None and synced_after <= credits_before:
                        spent = credits_before - synced_after
                    else:
                        spent = estimated_credits

                updated = self.pool.record_consumption(
                    account.account_id,
                    credits_used=spent,
                    synced_balance=synced_after,
                )

                out_path = getattr(result, "output_path", None)
                history_path = self.pool.store.pool_path.parent / "credits_history.jsonl"
                append_credit_history(
                    CreditHistoryEntry(
                        account_id=account.account_id,
                        plan=account.plan.value,
                        operation=operation_name,
                        model=model_name,
                        project=project_name,
                        output_path=str(out_path) if isinstance(out_path, Path) else "",
                        credits_before=credits_before,
                        credits_after=updated.credits_remaining,
                        credits_spent=spent,
                        is_regeneration=is_regeneration,
                    ),
                    history_path=history_path,
                )
                return result

            except FlowQuotaExhaustedError as exc:
                last_error = exc
                self.pool.mark_exhausted(account.account_id)
                self.adapter.close_all()
            except FlowRateLimitError as exc:
                last_error = exc
                self.pool.mark_cooldown(
                    account.account_id, seconds=exc.retry_after_seconds
                )
                self.adapter.close_all()
            except FlowAuthRequiredError as exc:
                last_error = exc
                if operation_name == "music":
                    skipped_music_auth.add(account.account_id)
                else:
                    self.pool.mark_needs_auth(account.account_id)
                self.adapter.close_all()
            except FlowExecutionError as exc:
                msg = str(exc).lower()
                if "error transitorio" in msg or "tiempo de espera agotado" in msg:
                    last_error = exc
                    self.pool.mark_cooldown(account.account_id, seconds=120)
                    self.adapter.close_all()
                    continue
                raise

        if isinstance(last_error, FlowAuthRequiredError):
            raise AllAccountsNeedAuthError(
                f"No hay cuentas autenticadas disponibles: {last_error}"
            ) from last_error
        raise AllAccountsExhaustedError(
            f"No fue posible completar la operación tras rotar cuentas: {last_error}"
        ) from last_error

