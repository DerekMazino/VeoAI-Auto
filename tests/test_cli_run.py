"""Pruebas CLI para `run --dry-run`."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from veoai_auto.main import app

runner = CliRunner()


def test_cli_run_dry_run_json(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VEOAI_HOME", str(tmp_path / ".veoai"))
    runner.invoke(app, ["accounts", "add", "flow_main"])

    proj = tmp_path / "ProjDry"
    (proj / "prompts").mkdir(parents=True)
    (proj / "prompts" / "character_sheets.md").write_text(
        "## 1. A\n- **ID:** `CHAR_01`\n### Prompt de Generación\n`A`\n",
        encoding="utf-8",
    )
    (proj / "prompts" / "scene_keyframes_9x16.md").write_text(
        "### Escena S_01\n#### Keyframe Inicial Prompt (9:16)\n`Start`\n#### Motion Prompt (Veo)\n`Move`\n",
        encoding="utf-8",
    )

    res = runner.invoke(
        app,
        ["run", "--work-dir", str(proj), "--gate", "1,2,3", "--dry-run", "--json"],
    )
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["dry_run"] is True
    assert data["total_estimated_credits"] == 10  # 0 ref + 0 kf + 10 video
    assert data["pool_available_credits"] == 50
    assert data["sufficient_credits"] is True

