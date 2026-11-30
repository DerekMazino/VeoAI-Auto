"""Pruebas de endurecimiento, códigos de salida (0..4) y flujo completo Gates 4-5."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from veoai_auto.accounts.pool import AccountPoolManager
from veoai_auto.accounts.store import AccountPoolStore
from veoai_auto.core.errors import ExitCode
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.gates.base import ExecutionContext
from veoai_auto.gates.gate4_audio import Gate4Audio
from veoai_auto.gates.gate5_montage import Gate5Montage


def _run_cli(args: list[str], env_home: Path) -> subprocess.CompletedProcess:
    import os

    env = os.environ.copy()
    env["VEOAI_HOME"] = str(env_home)
    return subprocess.run(
        [sys.executable, "-m", "veoai_auto.main", *args],
        capture_output=True,
        text=True,
        env=env,
    )


def test_cli_exit_codes_0_1_2_3(tmp_path: Path) -> None:
    veoai_home = tmp_path / ".veoai"

    # ExitCode 1: directorio inexistente
    r1 = _run_cli(["doctor", "--input-dir", str(tmp_path / "missing")], veoai_home)
    assert r1.returncode == int(ExitCode.VALIDATION_ERROR)

    # ExitCode 2: todas las cuentas agotadas (0 créditos)
    mgr = AccountPoolManager(
        store=AccountPoolStore(veoai_home / "accounts_pool.json"),
        profiles_dir=veoai_home / "profiles",
    )
    mgr.add_account("acc1")
    mgr.mark_exhausted("acc1")
    r2 = _run_cli(
        ["image", "--prompt", "Hola", "--output", str(tmp_path / "x.png")],
        veoai_home,
    )
    assert r2.returncode == int(ExitCode.ALL_ACCOUNTS_EXHAUSTED)

    # ExitCode 3: todas las cuentas requieren reautenticación
    mgr.mark_needs_auth("acc1")
    r3 = _run_cli(
        ["image", "--prompt", "Hola", "--output", str(tmp_path / "x.png")],
        veoai_home,
    )
    assert r3.returncode == int(ExitCode.ALL_ACCOUNTS_NEED_AUTH)

    # ExitCode 0: dry-run con input-dir y output-dir separados
    in_dir = tmp_path / "entradas"
    out_dir = tmp_path / "salidas"
    (in_dir / "prompts").mkdir(parents=True)
    (in_dir / "audio").mkdir(parents=True)
    (in_dir / "prompts" / "character_sheets.md").write_text(
        "## 1. A\n- **ID:** `CHAR_01`\n### Prompt de Generación\n`Hero`\n",
        encoding="utf-8",
    )
    (in_dir / "prompts" / "scene_keyframes_9x16.md").write_text(
        "### Escena S_01\n#### Keyframe Inicial Prompt (9:16)\n`Start`\n#### Motion Prompt (Veo)\n`Move`\n",
        encoding="utf-8",
    )
    (in_dir / "audio" / "sound_script.md").write_text(
        "#### [00:00] ESCENA S_01\n- **Texto con Puntuación Rítmica:** Hola\n",
        encoding="utf-8",
    )

    r0 = _run_cli(
        [
            "run",
            "--input-dir",
            str(in_dir),
            "--output-dir",
            str(out_dir),
            "--gate",
            "all",
            "--dry-run",
            "--json",
        ],
        veoai_home,
    )
    assert r0.returncode == int(ExitCode.SUCCESS), r0.stderr
    data = json.loads(r0.stdout)
    assert len(data["gates"]) == 5
    assert not out_dir.exists()  # dry-run no crea archivos ni directorios


def test_gate4_and_gate5_execution_with_mocks(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VEOAI_HOME", str(tmp_path / ".veoai"))
    proj = tmp_path / "ProyectoMock"
    (proj / "audio").mkdir(parents=True)
    (proj / "video").mkdir(parents=True)
    (proj / "audio" / "sound_script.md").write_text(
        "#### [00:00] ESCENA S_01\n- **Texto con Puntuación Rítmica:** Prueba\n",
        encoding="utf-8",
    )
    paths = WorkspacePaths.resolve(work_dir=proj)

    def fake_edge(text: str, out: Path, voice: str = "") -> Path:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp3")
        return out

    def fake_concat(clips: list[Path], out: Path) -> Path:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"master_mp3")
        return out

    monkeypatch.setattr("veoai_auto.gates.gate4_audio.generate_tts_edge", fake_edge)
    monkeypatch.setattr("veoai_auto.gates.gate4_audio.probe_duration_seconds", lambda _p: 3.5)
    monkeypatch.setattr("veoai_auto.gates.gate4_audio.concatenate_audio_mp3", fake_concat)

    g4_res = Gate4Audio().run(paths, ExecutionContext(audio_step="voices"))
    assert g4_res.generated_count == 1
    assert (paths.audio_dir / "voiceover_master.mp3").exists()
    durations = json.loads((paths.audio_dir / "scene_durations.json").read_text(encoding="utf-8"))
    assert durations == {"S_01": 3.5}

    monkeypatch.setattr(
        "veoai_auto.gates.gate5_montage.transcribe_to_ass",
        lambda _v, out: out.write_text("[Script Info]\n", encoding="utf-8") or out,
    )
    monkeypatch.setattr(
        "veoai_auto.gates.gate5_montage.render_master_video",
        lambda _p, out, _s: out.write_bytes(b"mp4") or out,
    )

    g5_res = Gate5Montage().run(paths, ExecutionContext())
    assert g5_res.generated_count == 2
    assert (paths.output_dir / "ProyectoMock_Master.mp4").exists()

    # Segunda ejecución usa caché
    g5_cached = Gate5Montage().run(paths, ExecutionContext())
    assert g5_cached.cached_count == 2
