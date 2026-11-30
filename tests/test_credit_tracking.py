"""Pruebas para seguimiento exacto de créditos, planes y reportes de consumo."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from typer.testing import CliRunner

from veoai_auto.accounts.failover import FlowFailoverExecutor
from veoai_auto.accounts.history import load_credit_history, summarize_credit_history
from veoai_auto.accounts.pool import AccountPoolManager
from veoai_auto.accounts.store import AccountPoolStore
from veoai_auto.core.models import AccountPlan, AccountRecord
from veoai_auto.flow.adapter import FlowResult, ImageRequest
from veoai_auto.flow.playwright_flow import PlaywrightFlowSession
from veoai_auto.main import app

runner = CliRunner()


def test_parse_credits_text_variants() -> None:
    assert PlaywrightFlowSession._parse_credits_text("950 puntos de Google Flow") == 950
    assert PlaywrightFlowSession._parse_credits_text("1,250 Google Flow credits") == 1250
    assert PlaywrightFlowSession._parse_credits_text("50 créditos") == 50
    assert PlaywrightFlowSession._parse_credits_text("Sin número aquí") is None


def test_history_tracking_and_cli_report(tmp_path: Path, monkeypatch) -> None:
    veoai_home = tmp_path / ".veoai"
    monkeypatch.setenv("VEOAI_HOME", str(veoai_home))

    store = AccountPoolStore(veoai_home / "accounts_pool.json")
    mgr = AccountPoolManager(store=store, profiles_dir=veoai_home / "profiles")
    mgr.add_account(
        "pro_1",
        email="pro@gmail.com",
        plan=AccountPlan.PRO,
        daily_allowance=1000,
        now=datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc),
    )

    class LiveFakeSession:
        def __init__(self, acc: AccountRecord):
            self.account = acc
            self.balance = 950

        def sync_credits(self):
            return self.balance

        def generate_image(self, req: ImageRequest) -> FlowResult:
            req.output_path.parent.mkdir(parents=True, exist_ok=True)
            req.output_path.write_bytes(b"img")
            before = self.balance
            self.balance -= 5
            return FlowResult(
                output_path=req.output_path,
                account_id=self.account.account_id,
                credits_before=before,
                credits_after=self.balance,
                credits_spent=5,
            )

        def generate_video(self, req):
            raise NotImplementedError

        def close(self):
            pass

    class LiveFakeAdapter:
        def open_session(self, acc: AccountRecord, headless: bool = True):
            return LiveFakeSession(acc)

        def interactive_login(self, acc: AccountRecord):
            pass

        def close_all(self):
            pass

    executor = FlowFailoverExecutor(mgr, LiveFakeAdapter())
    out_file = tmp_path / "proj" / "frame.png"
    res1 = executor.execute(
        lambda s, _a: s.generate_image(ImageRequest(prompt="test", output_path=out_file)),
        estimated_credits=1,
        operation_name="image",
        project_name="proj",
        is_regeneration=False,
    )
    assert res1.credits_before == 950
    assert res1.credits_after == 945
    assert res1.credits_spent == 5

    # Segunda ejecución marcada como regeneración
    executor.execute(
        lambda s, _a: s.generate_image(ImageRequest(prompt="test2", output_path=out_file)),
        estimated_credits=1,
        operation_name="image",
        project_name="proj",
        is_regeneration=True,
    )

    entries = load_credit_history()
    assert len(entries) == 2
    summary = summarize_credit_history(entries)
    assert summary["total_credits_spent"] == 10
    assert summary["average_per_request"] == 5.0
    assert summary["regenerations"] == 1

    rep = runner.invoke(app, ["accounts", "report", "--json"])
    assert rep.exit_code == 0, rep.output
    rep_data = json.loads(rep.output)
    assert rep_data["total_requests"] == 2
    assert rep_data["total_credits_spent"] == 10

