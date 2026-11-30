"""Pruebas de failover automático multi-cuenta con FlowFailoverExecutor."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional

import pytest

from veoai_auto.accounts.failover import FlowFailoverExecutor
from veoai_auto.accounts.pool import AccountPoolManager
from veoai_auto.accounts.store import AccountPoolStore
from veoai_auto.core.errors import AllAccountsExhaustedError, AllAccountsNeedAuthError
from veoai_auto.core.models import AccountRecord, AccountStatus
from veoai_auto.flow.adapter import (
    FlowAuthRequiredError,
    FlowQuotaExhaustedError,
    FlowRateLimitError,
    FlowResult,
    ImageRequest,
    VideoRequest,
)


class FakeSession:
    def __init__(self, account: AccountRecord, behavior: Dict[str, str], balances: Dict[str, int]):
        self.account = account
        self._behavior = behavior
        self._balances = balances

    def sync_credits(self) -> Optional[int]:
        return self._balances.get(self.account.account_id)

    def generate_image(self, request: ImageRequest) -> FlowResult:
        action = self._behavior.get(self.account.account_id, "ok")
        if action == "quota":
            raise FlowQuotaExhaustedError("Sin créditos en Flow")
        if action == "rate_limit":
            raise FlowRateLimitError("429", retry_after_seconds=30)
        if action == "auth":
            raise FlowAuthRequiredError("Login requerido")

        request.output_path.parent.mkdir(parents=True, exist_ok=True)
        request.output_path.write_bytes(b"fake_png")
        new_bal = max(0, self._balances.get(self.account.account_id, 50) - 1)
        self._balances[self.account.account_id] = new_bal
        return FlowResult(
            output_path=request.output_path,
            account_id=self.account.account_id,
            credits_after=new_bal,
        )

    def generate_video(self, request: VideoRequest) -> FlowResult:
        raise NotImplementedError

    def close(self) -> None:
        pass


class FakeAdapter:
    def __init__(self, behavior: Dict[str, str], balances: Dict[str, int]):
        self.behavior = behavior
        self.balances = balances
        self.closed_count = 0

    def open_session(self, account: AccountRecord, headless: bool = True) -> FakeSession:
        return FakeSession(account, self.behavior, self.balances)

    def interactive_login(self, account: AccountRecord) -> None:
        pass

    def close_all(self) -> None:
        self.closed_count += 1


def _make_pool(tmp_path: Path) -> AccountPoolManager:
    store = AccountPoolStore(tmp_path / "pool.json")
    mgr = AccountPoolManager(store=store, profiles_dir=tmp_path / "profiles")
    now = datetime(2026, 11, 26, 10, 0, tzinfo=timezone.utc)
    mgr.add_account("acc1", priority=1, now=now)
    mgr.add_account("acc2", priority=2, now=now)
    mgr.add_account("acc3", priority=3, now=now)
    return mgr


def test_failover_rotates_on_quota_and_rate_limit_and_auth(tmp_path: Path) -> None:
    mgr = _make_pool(tmp_path)
    behavior = {"acc1": "quota", "acc2": "rate_limit", "acc3": "ok"}
    balances = {"acc1": 50, "acc2": 50, "acc3": 20}
    adapter = FakeAdapter(behavior, balances)
    executor = FlowFailoverExecutor(mgr, adapter)

    out = tmp_path / "img.png"
    res = executor.execute(
        lambda s, _a: s.generate_image(ImageRequest(prompt="test", output_path=out)),
        estimated_credits=1,
    )
    assert res.account_id == "acc3"
    assert res.credits_after == 19
    assert out.exists()

    accounts = {a.account_id: a for a in mgr.list_accounts()}
    assert accounts["acc1"].status == AccountStatus.EXHAUSTED
    assert accounts["acc2"].status == AccountStatus.COOLDOWN
    assert accounts["acc3"].credits_remaining == 19


def test_failover_all_need_auth_raises(tmp_path: Path) -> None:
    mgr = _make_pool(tmp_path)
    behavior = {"acc1": "auth", "acc2": "auth", "acc3": "auth"}
    balances = {"acc1": 50, "acc2": 50, "acc3": 50}
    executor = FlowFailoverExecutor(mgr, FakeAdapter(behavior, balances))

    with pytest.raises(AllAccountsNeedAuthError):
        executor.execute(
            lambda s, _a: s.generate_image(
                ImageRequest(prompt="test", output_path=tmp_path / "x.png")
            ),
            estimated_credits=1,
        )


def test_failover_skips_account_with_low_live_balance(tmp_path: Path) -> None:
    mgr = _make_pool(tmp_path)
    # acc1 reports 0 live credits on sync_credits(); acc2 has 50 and succeeds
    behavior = {"acc1": "ok", "acc2": "ok", "acc3": "ok"}
    balances = {"acc1": 0, "acc2": 50, "acc3": 50}
    executor = FlowFailoverExecutor(mgr, FakeAdapter(behavior, balances))

    res = executor.execute(
        lambda s, _a: s.generate_image(
            ImageRequest(prompt="test", output_path=tmp_path / "y.png")
        ),
        estimated_credits=1,
    )
    assert res.account_id == "acc2"

    # If all accounts report 0 live credits, raises AllAccountsExhaustedError
    balances2 = {"acc1": 0, "acc2": 0, "acc3": 0}
    executor2 = FlowFailoverExecutor(mgr, FakeAdapter(behavior, balances2))
    with pytest.raises(AllAccountsExhaustedError):
        executor2.execute(
            lambda s, _a: s.generate_image(
                ImageRequest(prompt="test", output_path=tmp_path / "z.png")
            ),
            estimated_credits=1,
        )

