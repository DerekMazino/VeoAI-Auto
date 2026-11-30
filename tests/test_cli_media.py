"""Pruebas CLI para `image`, `video` y `one-shot` con adaptador simulado."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from veoai_auto.flow.adapter import FlowResult
from veoai_auto.main import app

runner = CliRunner()


def test_cli_one_shot_and_image_with_mocked_adapter(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VEOAI_HOME", str(tmp_path / ".veoai"))
    runner.invoke(app, ["accounts", "add", "flow_main"])

    class DummySession:
        def __init__(self, acc):
            self.account = acc

        def sync_credits(self):
            return 50

        def generate_image(self, req):
            req.output_path.parent.mkdir(parents=True, exist_ok=True)
            req.output_path.write_bytes(b"pngdata")
            return FlowResult(
                output_path=req.output_path,
                account_id=self.account.account_id,
                credits_after=49,
            )

        def generate_video(self, req):
            req.output_path.parent.mkdir(parents=True, exist_ok=True)
            req.output_path.write_bytes(b"mp4data")
            return FlowResult(
                output_path=req.output_path,
                account_id=self.account.account_id,
                credits_after=40,
            )

        def close(self):
            pass

    class DummyAdapter:
        def __init__(self, headless=True):
            self.headless = headless

        def open_session(self, acc, headless=True):
            return DummySession(acc)

        def interactive_login(self, acc):
            pass

        def close_all(self):
            pass

    monkeypatch.setattr("veoai_auto.cli.media.PlaywrightFlowAdapter", DummyAdapter)

    out_dir = tmp_path / "renders"
    res = runner.invoke(
        app,
        [
            "one-shot",
            "--prompt",
            "Ciudad futurista --ar 9:16",
            "--output-dir",
            str(out_dir),
            "--name",
            "demo",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["account_id"] == "flow_main"
    assert data["credits_after"] == 40
    assert (out_dir / "demo.mp4").exists()

    img_out = tmp_path / "frame.png"
    res_img = runner.invoke(
        app,
        ["image", "--prompt", "Un faro", "--output", str(img_out), "--json"],
    )
    assert res_img.exit_code == 0, res_img.output
    assert img_out.exists()

