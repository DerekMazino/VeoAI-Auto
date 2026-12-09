"""Pruebas para AccountPoolManager: reset 00:00 UTC, drain_first y failover."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from veoai_auto.accounts.pool import AccountPoolManager
from veoai_auto.accounts.store import AccountPoolStore
from veoai_auto.core.errors import (
    AllAccountsExhaustedError,
    AllAccountsNeedAuthError,
)
from veoai_auto.core.models import AccountStatus, SelectionStrategy


def _make_manager(tmp_path: Path) -> AccountPoolManager:
    store = AccountPoolStore(pool_path=tmp_path / "accounts_pool.json")
    return AccountPoolManager(store=store, profiles_dir=tmp_path / "profiles")


def test_add_and_drain_first_failover(tmp_path: Path) -> None:
    mgr = _make_manager(tmp_path)
    day1 = datetime(2026, 11, 24, 15, 0, tzinfo=timezone.utc)

    mgr.add_account("acc1", email="a1@gmail.com", daily_allowance=50, priority=1, now=day1)
    mgr.add_account("acc2", email="a2@gmail.com", daily_allowance=50, priority=2, now=day1)

    selected = mgr.acquire_account(min_credits=10, now=day1)
    assert selected.account_id == "acc1"

    # Consume 45 credits on acc1 -> 5 remaining
    acc1 = mgr.record_consumption("acc1", credits_used=45, now=day1)
    assert acc1.credits_remaining == 5
    assert acc1.status == AccountStatus.ACTIVE

    # Requesting 10 credits should automatically skip acc1 (5 < 10) and pick acc2
    selected2 = mgr.acquire_account(min_credits=10, now=day1)
    assert selected2.account_id == "acc2"

    # Exhaust acc1 completely
    mgr.mark_exhausted("acc1", now=day1)
    # Requesting 1 credit still picks acc2
    assert mgr.acquire_account(min_credits=1, now=day1).account_id == "acc2"


def test_daily_rolling_24h_reset_from_first_generation(tmp_path: Path) -> None:
    mgr = _make_manager(tmp_path)
    t0 = datetime(2026, 11, 24, 15, 0, tzinfo=timezone.utc)
    t_23h = datetime(2026, 11, 25, 14, 59, tzinfo=timezone.utc)
    t_24h = datetime(2026, 11, 25, 15, 0, tzinfo=timezone.utc)

    mgr.add_account("acc1", daily_allowance=50, now=t0)
    mgr.record_consumption("acc1", 10, now=t0)
    mgr.mark_exhausted("acc1", now=t0)

    # 23h59m after first generation: still exhausted
    with pytest.raises(AllAccountsExhaustedError):
        mgr.acquire_account(min_credits=1, now=t_23h)

    # 24h after first generation: resets to 50 ACTIVE credits
    acc1_next_day = mgr.acquire_account(min_credits=1, now=t_24h)
    assert acc1_next_day.account_id == "acc1"
    assert acc1_next_day.credits_remaining == 50
    assert acc1_next_day.status == AccountStatus.ACTIVE


def test_monthly_reset_on_billing_day(tmp_path: Path) -> None:
    mgr = _make_manager(tmp_path)
    nov26 = datetime(2026, 11, 26, 20, 0, tzinfo=timezone.utc)
    nov27 = datetime(2026, 11, 27, 0, 5, tzinfo=timezone.utc)

    mgr.add_account(
        "flow_main",
        plan="pro",
        daily_allowance=50,
        monthly_allowance=1000,
        monthly_reset_day=27,
        now=nov26,
    )
    mgr.mark_exhausted("flow_main", now=nov26)

    with pytest.raises(AllAccountsExhaustedError):
        mgr.acquire_account(min_credits=1, now=nov26)

    acc = mgr.acquire_account(min_credits=1, now=nov27)
    assert acc.account_id == "flow_main"
    assert acc.credits_remaining == 1000
    assert acc.status == AccountStatus.ACTIVE


def test_reserved_account_requires_approval(tmp_path: Path) -> None:
    mgr = _make_manager(tmp_path)
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)

    mgr.add_account("alt1", daily_allowance=50, priority=1, now=now)
    mgr.add_account(
        "flow_main",
        plan="pro",
        daily_allowance=50,
        monthly_allowance=1000,
        monthly_reset_day=27,
        reserved_for_long_form=True,
        priority=10,
        now=now,
    )

    # While alt1 has credits, alt1 is chosen by default; in Long-Form (prefer_reserved=True), flow_main goes first
    assert mgr.acquire_account(min_credits=1, now=now).account_id == "alt1"
    assert (
        mgr.acquire_account(min_credits=1, now=now, allow_reserved=True, prefer_reserved=True).account_id
        == "flow_main"
    )

    # When alt1 is exhausted, reserved account is blocked without approval
    mgr.mark_exhausted("alt1", now=now)
    with pytest.raises(AllAccountsExhaustedError):
        mgr.acquire_account(min_credits=1, now=now)

    # Denied callback also blocks
    with pytest.raises(AllAccountsExhaustedError):
        mgr.acquire_account(min_credits=1, now=now, approval_callback=lambda _: False)

    # Approved callback or allow_reserved=True grants access
    acc = mgr.acquire_account(min_credits=1, now=now, approval_callback=lambda _: True)
    assert acc.account_id == "flow_main"
    assert mgr.acquire_account(min_credits=1, now=now, allow_reserved=True).account_id == "flow_main"


def test_cooldown_and_needs_auth_states(tmp_path: Path) -> None:
    mgr = _make_manager(tmp_path)
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)

    mgr.add_account("acc1", priority=1, now=now)
    mgr.add_account("acc2", priority=2, now=now)

    mgr.mark_cooldown("acc1", seconds=30, now=now)
    # While acc1 is in cooldown, acc2 is selected
    assert mgr.acquire_account(min_credits=1, now=now).account_id == "acc2"

    # After cooldown expires, acc1 becomes eligible again
    later = now + timedelta(seconds=31)
    assert mgr.acquire_account(min_credits=1, now=later).account_id == "acc1"

    # If all accounts need auth, raises AllAccountsNeedAuthError
    mgr.mark_needs_auth("acc1")
    mgr.mark_needs_auth("acc2")
    with pytest.raises(AllAccountsNeedAuthError):
        mgr.acquire_account(min_credits=1, now=later)


def test_round_robin_strategy(tmp_path: Path) -> None:
    mgr = _make_manager(tmp_path)
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    mgr.add_account("acc1", priority=1, now=now)
    mgr.add_account("acc2", priority=1, now=now)

    first = mgr.acquire_account(strategy=SelectionStrategy.ROUND_ROBIN, now=now)
    second = mgr.acquire_account(strategy=SelectionStrategy.ROUND_ROBIN, now=now)
    assert {first.account_id, second.account_id} == {"acc1", "acc2"}


def test_zero_credit_image_reuses_exhausted_account(tmp_path: Path) -> None:
    mgr = _make_manager(tmp_path)
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    mgr.add_account("alt1", priority=1, now=now)
    mgr.add_account("alt2", priority=2, now=now)
    mgr.mark_exhausted("alt1", now=now)

    # Zero-credit operations (images) can still reuse alt1 even when exhausted
    assert mgr.acquire_account(min_credits=0, now=now).account_id == "alt1"
    # Video operations (min_credits=10) skip exhausted alt1 and pick alt2
    assert mgr.acquire_account(min_credits=10, now=now).account_id == "alt2"


def test_long_form_requires_primary_account_exclusively(tmp_path: Path) -> None:
    mgr = _make_manager(tmp_path)
    now = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    mgr.add_account("alt1", priority=1, daily_allowance=50, now=now)
    mgr.add_account(
        "flow_main",
        plan="pro",
        priority=10,
        daily_allowance=50,
        monthly_allowance=1000,
        reserved_for_long_form=True,
        now=now,
    )
    assert mgr.acquire_account(min_credits=10, now=now, require_reserved=True).account_id == "flow_main"
    # If primary is exhausted, Long-Form must notify/raise instead of falling back to alt1
    mgr.mark_exhausted("flow_main", now=now)
    with pytest.raises(AllAccountsExhaustedError):
        mgr.acquire_account(min_credits=10, now=now, require_reserved=True)

