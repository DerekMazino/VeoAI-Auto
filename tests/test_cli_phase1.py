"""Pruebas de integración CLI para `accounts` y `doctor`."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from veoai_auto.main import app

runner = CliRunner()


def test_cli_accounts_crud_and_doctor(tmp_path: Path, monkeypatch) -> None:
    veoai_home = tmp_path / ".veoai"
    monkeypatch.setenv("VEOAI_HOME", str(veoai_home))

    res_add = runner.invoke(
        app,
        ["accounts", "add", "flow_1", "--email", "u1@gmail.com", "--json"],
    )
    assert res_add.exit_code == 0, res_add.output
    data_add = json.loads(res_add.output)
    assert data_add["account_id"] == "flow_1"
    assert data_add["credits_remaining"] == 50

    res_list = runner.invoke(app, ["accounts", "list", "--json"])
    assert res_list.exit_code == 0, res_list.output
    data_list = json.loads(res_list.output)
    assert len(data_list) == 1

    # Workspace válido para Compuerta 1
    proj = tmp_path / "ProjA"
    (proj / "prompts").mkdir(parents=True)
    (proj / "prompts" / "character_sheets.md").write_text("## 1.\n", encoding="utf-8")

    res_doc = runner.invoke(
        app,
        ["doctor", "--work-dir", str(proj), "--gate", "1", "--json"],
    )
    assert res_doc.exit_code == 0, res_doc.output
    doc_data = json.loads(res_doc.output)
    assert doc_data["accounts"]["count"] == 1
    assert doc_data["accounts"]["total_active_credits"] == 50
    assert doc_data["workspace_errors"] == []

