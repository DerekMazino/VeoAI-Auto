"""Pruebas unitarias y CLI para la validación diaria de créditos de Google Flow."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Union

from typer.testing import CliRunner

from veoai_auto.accounts.credit_sync import run_daily_credit_check
from veoai_auto.accounts.pool import AccountPoolManager
from veoai_auto.accounts.store import AccountPoolStore
from veoai_auto.core.models import AccountPlan, AccountRecord, AccountStatus
from veoai_auto.flow.adapter import FlowAuthRequiredError
from veoai_auto.main import app

runner = CliRunner()


class _FakeSession:
    def __init__(self, outcome: Union[int, Exception, None]) -> None:
        self._outcome = outcome

    def sync_credits(self) -> Optional[int]:
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome


class _FakeFlowAdapter:
    def __init__(self, outcomes: Dict[str, Union[int, Exception, None]]) -> None:
        self._outcomes = outcomes
        self.opened: List[str] = []
        self.headless_calls: List[bool] = []
        self.closed_count = 0

    def open_session(self, account: AccountRecord, headless: bool = True) -> _FakeSession:
        self.opened.append(account.account_id)
        self.headless_calls.append(headless)
        outcome = self._outcomes.get(account.account_id)
        if isinstance(outcome, FlowAuthRequiredError):
            raise outcome
        return _FakeSession(outcome)

    def close_all(self) -> None:
        self.closed_count += 1


def _make_manager(tmp_path: Path) -> AccountPoolManager:
    store = AccountPoolStore(tmp_path / "accounts_pool.json")
    return AccountPoolManager(store=store, profiles_dir=tmp_path / "profiles")


def test_daily_credit_check_runs_once_per_day_and_respects_force(tmp_path: Path) -> None:
    mgr = _make_manager(tmp_path)
    mgr.add_account("flow_main", email="main@test.com", plan=AccountPlan.PRO, monthly_allowance=1000, priority=10)
    mgr.add_account("flow_alt1", email="alt1@test.com", plan=AccountPlan.FREE, priority=1)
    mgr.add_account("flow_alt2", email="alt2@test.com", plan=AccountPlan.FREE, priority=2)
    mgr.add_account("flow_alt3", email="alt3@test.com", plan=AccountPlan.FREE, priority=3)
    mgr.add_account("flow_disabled", email="off@test.com", plan=AccountPlan.FREE, priority=4)

    mgr.mark_exhausted("flow_alt1")
    mgr.set_status("flow_disabled", AccountStatus.DISABLED)

    day1 = date(2026, 12, 10)
    adapter = _FakeFlowAdapter(
        {
            "flow_main": 880,
            "flow_alt1": 50,  # Recargó -> debe volver a ACTIVE
            "flow_alt2": 0,   # Sin créditos -> debe pasar a EXHAUSTED
            "flow_alt3": FlowAuthRequiredError("Sesión expirada"),
        }
    )

    assert mgr.needs_daily_credit_check(today_local=day1) is True
    res1 = run_daily_credit_check(mgr, force=False, headless=True, adapter=adapter, today_local=day1)

    assert res1.executed is True
    assert res1.forced is False
    assert res1.check_date == "2026-12-10"
    assert set(adapter.opened) == {"flow_main", "flow_alt1", "flow_alt2", "flow_alt3"}
    assert "flow_disabled" not in adapter.opened
    assert all(h is True for h in adapter.headless_calls)

    accounts = {a.account_id: a for a in mgr.list_accounts()}
    assert accounts["flow_main"].credits_remaining == 880
    assert accounts["flow_main"].status == AccountStatus.ACTIVE
    assert accounts["flow_alt1"].credits_remaining == 50
    assert accounts["flow_alt1"].status == AccountStatus.ACTIVE
    assert accounts["flow_alt2"].credits_remaining == 0
    assert accounts["flow_alt2"].status == AccountStatus.EXHAUSTED
    assert accounts["flow_alt3"].status == AccountStatus.NEEDS_AUTH
    assert accounts["flow_disabled"].status == AccountStatus.DISABLED
    assert res1.total_available_credits == 930

    # Segunda ejecución el mismo día sin force: no debe volver a consultar
    assert mgr.needs_daily_credit_check(today_local=day1) is False
    adapter.opened.clear()
    res2 = run_daily_credit_check(mgr, force=False, headless=True, adapter=adapter, today_local=day1)
    assert res2.executed is False
    assert adapter.opened == []

    # Ejecución forzada el mismo día (solicitada por el usuario): sí debe consultar
    res3 = run_daily_credit_check(mgr, force=True, headless=True, adapter=adapter, today_local=day1)
    assert res3.executed is True
    assert res3.forced is True
    assert len(adapter.opened) == 4

    # Día siguiente: debe volver a ejecutarse automáticamente sin force
    day2 = day1 + timedelta(days=1)
    assert mgr.needs_daily_credit_check(today_local=day2) is True
    adapter.opened.clear()
    res4 = run_daily_credit_check(mgr, force=False, headless=True, adapter=adapter, today_local=day2)
    assert res4.executed is True
    assert res4.check_date == "2026-12-11"
    assert len(adapter.opened) == 4


def test_daily_credit_check_continues_on_unexpected_account_error(tmp_path: Path) -> None:
    mgr = _make_manager(tmp_path)
    mgr.add_account("flow_alt1", email="alt1@test.com")
    mgr.add_account("flow_alt2", email="alt2@test.com")

    adapter = _FakeFlowAdapter(
        {
            "flow_alt1": RuntimeError("Timeout de red"),
            "flow_alt2": 40,
        }
    )
    res = run_daily_credit_check(
        mgr, force=True, adapter=adapter, today_local=date(2026, 12, 10)
    )
    assert res.executed is True
    by_id = {o.account_id: o for o in res.outcomes}
    assert by_id["flow_alt1"].synced is False
    assert "Timeout de red" in (by_id["flow_alt1"].error or "")
    assert by_id["flow_alt2"].synced is True
    assert by_id["flow_alt2"].current_credits == 40


def test_cli_check_credits_and_if_needed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VEOAI_HOME", str(tmp_path / ".veoai"))
    runner.invoke(app, ["accounts", "add", "flow_alt1", "--email", "alt1@test.com"])

    fake = _FakeFlowAdapter({"flow_alt1": 30})
    monkeypatch.setattr(
        "veoai_auto.flow.playwright_flow.PlaywrightFlowAdapter",
        lambda headless=True, **kwargs: fake,
    )

    # 1) Solicitud explícita (--force por defecto)
    r1 = runner.invoke(app, ["accounts", "check-credits", "--json"])
    assert r1.exit_code == 0, r1.output
    data1 = json.loads(r1.output)
    assert data1["executed"] is True
    assert data1["total_available_credits"] == 30

    # 2) Con --if-needed el mismo día ya no vuelve a abrir el navegador
    fake.opened.clear()
    r2 = runner.invoke(app, ["accounts", "check-credits", "--if-needed", "--json"])
    assert r2.exit_code == 0, r2.output
    data2 = json.loads(r2.output)
    assert data2["executed"] is False
    assert fake.opened == []


def test_cli_run_triggers_daily_credit_check_once_and_respects_skip(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VEOAI_HOME", str(tmp_path / ".veoai"))
    runner.invoke(app, ["accounts", "add", "flow_alt1", "--email", "alt1@test.com"])

    proj = tmp_path / "ProjCheck"
    (proj / "prompts").mkdir(parents=True)
    (proj / "prompts" / "character_sheets.md").write_text(
        "## 1. A\n- **ID:** `CHAR_01`\n### Prompt de Generación\n`A`\n",
        encoding="utf-8",
    )
    # Pre-cacheamos CHAR_01 para que la Compuerta 1 no intente generar nada en Flow
    (proj / "characters").mkdir(parents=True)
    (proj / "characters" / "CHAR_01.png").write_bytes(b"fake-png")

    calls: List[bool] = []

    def _fake_check(manager: AccountPoolManager, **kwargs):
        calls.append(kwargs.get("headless", True))
        manager.mark_daily_credit_check_completed()
        from veoai_auto.accounts.credit_sync import DailyCreditCheckResult

        return DailyCreditCheckResult(
            executed=True,
            forced=False,
            check_date="2026-12-10",
            outcomes=[],
            total_available_credits=manager.total_available_credits(),
        )

    monkeypatch.setattr("veoai_auto.cli.run.run_daily_credit_check", _fake_check)

    # Con --skip-credit-check NO se ejecuta
    r_skip = runner.invoke(
        app,
        ["run", "--work-dir", str(proj), "--gate", "1", "--skip-credit-check", "--json"],
    )
    assert r_skip.exit_code == 0, r_skip.output
    assert calls == []

    # Primera ejecución real del día SÍ ejecuta el check en modo headless=True
    r_first = runner.invoke(
        app,
        ["run", "--work-dir", str(proj), "--gate", "1", "--json"],
    )
    assert r_first.exit_code == 0, r_first.output
    assert calls == [True]

    # Segunda ejecución del mismo día ya NO lo vuelve a disparar
    r_second = runner.invoke(
        app,
        ["run", "--work-dir", str(proj), "--gate", "1", "--json"],
    )
    assert r_second.exit_code == 0, r_second.output
    assert calls == [True]

