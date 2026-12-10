"""Gestor del pool multi-cuenta de Google Flow y recarga diaria (50 créditos/día)."""

from __future__ import annotations

import calendar
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, List, Optional

from veoai_auto.accounts.store import AccountPoolStore
from veoai_auto.core.config import DEFAULT_DAILY_ALLOWANCE, get_profiles_dir
from veoai_auto.core.errors import (
    AllAccountsExhaustedError,
    AllAccountsNeedAuthError,
    ValidationError,
)
from veoai_auto.core.models import (
    AccountPlan,
    AccountRecord,
    AccountsPool,
    AccountStatus,
    SelectionStrategy,
)


def _as_utc(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _current_monthly_reset_dt(now_utc: datetime, reset_day: int) -> datetime:
    last_day = calendar.monthrange(now_utc.year, now_utc.month)[1]
    day = min(max(1, reset_day), last_day)
    candidate = now_utc.replace(day=day, hour=0, minute=0, second=0, microsecond=0)
    if now_utc >= candidate:
        return candidate
    # Si aún no llega el día de corte de este mes, el ciclo vigente inició el mes anterior
    prev_month = 12 if now_utc.month == 1 else now_utc.month - 1
    prev_year = now_utc.year - 1 if now_utc.month == 1 else now_utc.year
    prev_last = calendar.monthrange(prev_year, prev_month)[1]
    prev_day = min(max(1, reset_day), prev_last)
    return datetime(prev_year, prev_month, prev_day, 0, 0, 0, tzinfo=timezone.utc)


class AccountPoolManager:
    """Administra cuentas, reset 24h/mensual, protección de cuenta principal y failover."""

    def __init__(
        self,
        store: Optional[AccountPoolStore] = None,
        profiles_dir: Optional[Path] = None,
    ) -> None:
        self.store = store or AccountPoolStore()
        self.profiles_dir = (profiles_dir or get_profiles_dir()).expanduser().resolve()

    def ensure_daily_reset(self, now: Optional[datetime] = None) -> AccountsPool:
        """Aplica recarga 24h móvil (créditos gratis) y recarga mensual en planes de pago."""
        current = _as_utc(now or datetime.now(timezone.utc))

        with self.store.lock():
            pool = self.store.load()
            changed = False

            for acc in pool.accounts:
                # 1) Recarga mensual para cuentas Plus / Pro / Ultra
                if (
                    acc.plan != AccountPlan.FREE
                    and acc.monthly_reset_day is not None
                    and acc.monthly_allowance > 0
                ):
                    cycle_dt = _current_monthly_reset_dt(current, acc.monthly_reset_day)
                    last_m = _as_utc(acc.last_monthly_reset_at) if acc.last_monthly_reset_at else None
                    if last_m is None or last_m < cycle_dt:
                        if acc.credits_remaining < acc.monthly_allowance:
                            acc.credits_remaining = acc.monthly_allowance
                        acc.last_monthly_reset_at = current
                        acc.cooldown_until = None
                        if acc.status in (AccountStatus.EXHAUSTED, AccountStatus.COOLDOWN):
                            acc.status = AccountStatus.ACTIVE
                        changed = True

                # 2) Recarga diaria gratuita: 24 horas después de la primera generación del ciclo
                if acc.first_used_in_cycle_at is not None:
                    first_use = _as_utc(acc.first_used_in_cycle_at)
                    if current >= first_use + timedelta(hours=24):
                        if acc.plan == AccountPlan.FREE:
                            acc.credits_remaining = acc.daily_allowance
                        else:
                            acc.credits_remaining = max(acc.credits_remaining, acc.daily_allowance)
                        acc.first_used_in_cycle_at = None
                        acc.last_reset_at = current
                        acc.cooldown_until = None
                        if acc.status in (AccountStatus.EXHAUSTED, AccountStatus.COOLDOWN):
                            acc.status = AccountStatus.ACTIVE
                        changed = True

                # 3) Cooldowns expirados
                if (
                    acc.status == AccountStatus.COOLDOWN
                    and acc.cooldown_until is not None
                ):
                    if current >= _as_utc(acc.cooldown_until):
                        acc.cooldown_until = None
                        acc.status = (
                            AccountStatus.ACTIVE
                            if acc.credits_remaining > 0
                            else AccountStatus.EXHAUSTED
                        )
                        changed = True

            if changed:
                self.store.save(pool)
            return pool

    def list_accounts(self, now: Optional[datetime] = None) -> List[AccountRecord]:
        """Retorna las cuentas del pool tras aplicar el reset diario si corresponde."""
        pool = self.ensure_daily_reset(now=now)
        return pool.accounts

    def add_account(
        self,
        account_id: str,
        email: str = "",
        plan: AccountPlan = AccountPlan.FREE,
        daily_allowance: int = DEFAULT_DAILY_ALLOWANCE,
        monthly_allowance: int = 0,
        monthly_reset_day: Optional[int] = None,
        reserved_for_long_form: bool = False,
        priority: int = 1,
        now: Optional[datetime] = None,
    ) -> AccountRecord:
        """Registra una nueva cuenta en el pool con su perfil persistente aislado."""
        clean_id = account_id.strip()
        if not clean_id:
            raise ValidationError("El alias de la cuenta (account_id) no puede estar vacío.")

        current = _as_utc(now or datetime.now(timezone.utc))
        profile_path = self.profiles_dir / clean_id
        profile_path.mkdir(parents=True, exist_ok=True)
        initial_credits = monthly_allowance if (plan != AccountPlan.FREE and monthly_allowance > 0) else daily_allowance

        with self.store.lock():
            pool = self.store.load()
            if any(acc.account_id == clean_id for acc in pool.accounts):
                raise ValidationError(f"Ya existe una cuenta con alias '{clean_id}'.")

            record = AccountRecord(
                account_id=clean_id,
                email=email.strip(),
                plan=plan,
                reserved_for_long_form=reserved_for_long_form,
                profile_dir=str(profile_path),
                daily_allowance=daily_allowance,
                monthly_allowance=monthly_allowance,
                monthly_reset_day=monthly_reset_day,
                credits_remaining=initial_credits,
                last_reset_at=current,
                last_monthly_reset_at=current if monthly_allowance > 0 else None,
                status=AccountStatus.ACTIVE,
                priority=priority,
            )
            pool.accounts.append(record)
            self.store.save(pool)
            return record

    def configure_account(
        self,
        account_id: str,
        plan: Optional[AccountPlan] = None,
        reserved_for_long_form: Optional[bool] = None,
        daily_allowance: Optional[int] = None,
        monthly_allowance: Optional[int] = None,
        monthly_reset_day: Optional[int] = None,
        priority: Optional[int] = None,
    ) -> AccountRecord:
        """Actualiza plan, reserva, cupo mensual o prioridad de una cuenta existente."""
        with self.store.lock():
            pool = self.store.load()
            acc = self._find_account(pool, account_id)
            if plan is not None:
                acc.plan = plan
            if reserved_for_long_form is not None:
                acc.reserved_for_long_form = reserved_for_long_form
            if daily_allowance is not None:
                acc.daily_allowance = daily_allowance
            if monthly_allowance is not None:
                acc.monthly_allowance = monthly_allowance
            if monthly_reset_day is not None:
                acc.monthly_reset_day = monthly_reset_day
            if priority is not None:
                acc.priority = priority
            self.store.save(pool)
            return acc

    def remove_account(self, account_id: str, delete_profile: bool = False) -> None:
        """Elimina una cuenta del pool (y opcionalmente su perfil local)."""
        with self.store.lock():
            pool = self.store.load()
            target = next((a for a in pool.accounts if a.account_id == account_id), None)
            if target is None:
                raise ValidationError(f"Cuenta no encontrada: '{account_id}'.")
            pool.accounts = [a for a in pool.accounts if a.account_id != account_id]
            self.store.save(pool)

        if delete_profile and target.profile_dir:
            profile = Path(target.profile_dir)
            if profile.exists():
                shutil.rmtree(profile, ignore_errors=True)

    def set_status(self, account_id: str, status: AccountStatus) -> AccountRecord:
        """Actualiza manualmente el estado de una cuenta (ej. DISABLED o ACTIVE)."""
        with self.store.lock():
            pool = self.store.load()
            target = self._find_account(pool, account_id)
            target.status = status
            if status == AccountStatus.ACTIVE:
                target.cooldown_until = None
            self.store.save(pool)
            return target

    def acquire_account(
        self,
        min_credits: int = 1,
        strategy: Optional[SelectionStrategy] = None,
        now: Optional[datetime] = None,
        allow_reserved: bool = False,
        prefer_reserved: bool = False,
        require_reserved: bool = False,
        approval_callback: Optional[Callable[[AccountRecord], bool]] = None,
    ) -> AccountRecord:
        """Selecciona la mejor cuenta disponible respetando reserva de cuenta principal."""
        current = _as_utc(now or datetime.now(timezone.utc))
        self.ensure_daily_reset(now=current)

        with self.store.lock():
            pool = self.store.load()
            if not pool.accounts:
                raise ValidationError(
                    "No hay cuentas configuradas. Registra una con 'veoai accounts add <alias>'."
                )

            non_disabled = [a for a in pool.accounts if a.status != AccountStatus.DISABLED]
            if not non_disabled:
                raise ValidationError("Todas las cuentas del pool están deshabilitadas.")

            if all(a.status == AccountStatus.NEEDS_AUTH for a in non_disabled):
                raise AllAccountsNeedAuthError(
                    "Todas las cuentas requieren reautenticación (NEEDS_AUTH)."
                )

            eligible_statuses = (
                (AccountStatus.ACTIVE, AccountStatus.EXHAUSTED)
                if min_credits == 0
                else (AccountStatus.ACTIVE,)
            )
            all_eligible = [
                a
                for a in non_disabled
                if a.status in eligible_statuses and a.credits_remaining >= min_credits
            ]
            if not all_eligible:
                total = sum(
                    a.credits_remaining
                    for a in non_disabled
                    if a.status == AccountStatus.ACTIVE
                )
                raise AllAccountsExhaustedError(
                    f"No hay cuentas con al menos {min_credits} créditos disponibles "
                    f"(saldo total activo: {total})."
                )

            if require_reserved:
                reserved_eligible = [a for a in all_eligible if a.reserved_for_long_form]
                if not reserved_eligible:
                    reserved_all = [a for a in non_disabled if a.reserved_for_long_form]
                    total_primary = sum(
                        a.credits_remaining
                        for a in reserved_all
                        if a.status == AccountStatus.ACTIVE
                    )
                    raise AllAccountsExhaustedError(
                        f"La cuenta primaria reservada para videos largos no tiene al menos "
                        f"{min_credits} créditos disponibles (saldo primaria: {total_primary})."
                    )
                eligible = reserved_eligible
            elif prefer_reserved:
                reserved_eligible = [a for a in all_eligible if a.reserved_for_long_form]
                eligible = reserved_eligible if reserved_eligible else all_eligible
            elif allow_reserved:
                eligible = all_eligible
            else:
                non_reserved = [a for a in all_eligible if not a.reserved_for_long_form]
                if non_reserved:
                    eligible = non_reserved
                else:
                    reserved_cand = all_eligible[0]
                    if approval_callback is not None and approval_callback(reserved_cand):
                        eligible = all_eligible
                    else:
                        raise AllAccountsExhaustedError(
                            f"Las cuentas alternativas se agotaron. La cuenta principal "
                            f"'{reserved_cand.account_id}' está reservada para videos largos; "
                            f"aprueba su uso con --allow-primary o --project-type long."
                        )

            active_strategy = strategy or pool.strategy
            if active_strategy == SelectionStrategy.DRAIN_FIRST:
                # Prioriza menor priority numérica y luego menor saldo suficiente para agotar una cuenta primero.
                selected = min(eligible, key=lambda a: (a.priority, a.credits_remaining))
            elif active_strategy == SelectionStrategy.HIGHEST_BALANCE:
                selected = max(eligible, key=lambda a: (a.credits_remaining, -a.priority))
            else:
                # ROUND_ROBIN sobre la lista ordenada por priority
                ordered = sorted(eligible, key=lambda a: (a.priority, a.account_id))
                idx = pool.round_robin_index % len(ordered)
                selected = ordered[idx]
                pool.round_robin_index = (idx + 1) % len(ordered)

            selected.last_used_at = current
            self.store.save(pool)
            return selected

    def record_consumption(
        self,
        account_id: str,
        credits_used: int,
        synced_balance: Optional[int] = None,
        now: Optional[datetime] = None,
    ) -> AccountRecord:
        """Actualiza créditos tras una operación (priorizando saldo real si se leyó de Flow)."""
        current = _as_utc(now or datetime.now(timezone.utc))
        with self.store.lock():
            pool = self.store.load()
            acc = self._find_account(pool, account_id)
            prev_credits = acc.credits_remaining
            if synced_balance is not None:
                acc.credits_remaining = max(0, synced_balance)
                acc.last_synced_at = current
            else:
                acc.credits_remaining = max(0, acc.credits_remaining - credits_used)

            if (credits_used > 0 or acc.credits_remaining < prev_credits) and acc.first_used_in_cycle_at is None:
                acc.first_used_in_cycle_at = current

            acc.last_used_at = current
            if acc.credits_remaining == 0:
                acc.status = AccountStatus.EXHAUSTED
            elif acc.status == AccountStatus.EXHAUSTED:
                acc.status = AccountStatus.ACTIVE

            self.store.save(pool)
            return acc

    def mark_exhausted(
        self, account_id: str, now: Optional[datetime] = None
    ) -> AccountRecord:
        """Marca una cuenta como agotada (0 créditos) para activar failover."""
        current = _as_utc(now or datetime.now(timezone.utc))
        with self.store.lock():
            pool = self.store.load()
            acc = self._find_account(pool, account_id)
            acc.credits_remaining = 0
            acc.status = AccountStatus.EXHAUSTED
            acc.last_synced_at = current
            if acc.first_used_in_cycle_at is None:
                acc.first_used_in_cycle_at = current
            self.store.save(pool)
            return acc

    def mark_cooldown(
        self,
        account_id: str,
        seconds: int = 60,
        now: Optional[datetime] = None,
    ) -> AccountRecord:
        """Pone una cuenta en pausa temporal (ej. tras HTTP 429)."""
        current = now or datetime.now(timezone.utc)
        with self.store.lock():
            pool = self.store.load()
            acc = self._find_account(pool, account_id)
            acc.status = AccountStatus.COOLDOWN
            acc.cooldown_until = current + timedelta(seconds=seconds)
            self.store.save(pool)
            return acc

    def update_synced_balance(
        self,
        account_id: str,
        synced_balance: int,
        now: Optional[datetime] = None,
    ) -> AccountRecord:
        """Actualiza el saldo real leído de Flow sin alterar last_used_at ni el ciclo 24h."""
        current = _as_utc(now or datetime.now(timezone.utc))
        with self.store.lock():
            pool = self.store.load()
            acc = self._find_account(pool, account_id)
            acc.credits_remaining = max(0, synced_balance)
            acc.last_synced_at = current
            if acc.status != AccountStatus.DISABLED:
                if acc.credits_remaining == 0:
                    acc.status = AccountStatus.EXHAUSTED
                elif acc.status in (
                    AccountStatus.EXHAUSTED,
                    AccountStatus.NEEDS_AUTH,
                    AccountStatus.COOLDOWN,
                ):
                    acc.status = AccountStatus.ACTIVE
                    acc.cooldown_until = None
            self.store.save(pool)
            return acc

    def needs_daily_credit_check(self, today_local: Optional[date] = None) -> bool:
        """Retorna True si hoy (fecha local) aún no se ha ejecutado la validación diaria."""
        target_date = (today_local or datetime.now().astimezone().date()).isoformat()
        with self.store.lock():
            pool = self.store.load()
        checkable = [a for a in pool.accounts if a.status != AccountStatus.DISABLED]
        if not checkable:
            return False
        return pool.last_daily_credit_check_date != target_date

    def mark_daily_credit_check_completed(
        self,
        today_local: Optional[date] = None,
        now: Optional[datetime] = None,
    ) -> None:
        """Registra que la validación diaria de créditos ya se ejecutó hoy."""
        target_date = (today_local or datetime.now().astimezone().date()).isoformat()
        current = _as_utc(now or datetime.now(timezone.utc))
        with self.store.lock():
            pool = self.store.load()
            pool.last_daily_credit_check_date = target_date
            pool.last_daily_credit_check_at = current
            self.store.save(pool)

    def mark_needs_auth(self, account_id: str) -> AccountRecord:
        """Marca una cuenta como pendiente de reautenticación manual."""
        with self.store.lock():
            pool = self.store.load()
            acc = self._find_account(pool, account_id)
            acc.status = AccountStatus.NEEDS_AUTH
            self.store.save(pool)
            return acc

    def total_available_credits(self, now: Optional[datetime] = None) -> int:
        """Retorna la suma de créditos activos disponibles en el pool."""
        accounts = self.list_accounts(now=now)
        return sum(
            a.credits_remaining for a in accounts if a.status == AccountStatus.ACTIVE
        )

    @staticmethod
    def _find_account(pool: AccountsPool, account_id: str) -> AccountRecord:
        target = next((a for a in pool.accounts if a.account_id == account_id), None)
        if target is None:
            raise ValidationError(f"Cuenta no encontrada en el pool: '{account_id}'.")
        return target

