"""Pruebas para Compuertas 4 y 5 (ASS subtitles, resolución visual, FFmpeg command, dry-run)."""

from __future__ import annotations

from pathlib import Path

from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.gates.base import ExecutionContext
from veoai_auto.gates.orchestrator import PipelineOrchestrator
from veoai_auto.media.ffmpeg_ops import (
    WordTiming,
    build_ass_subtitles,
    build_montage_command,
    resolve_visual_assets,
)


def test_build_ass_subtitles_and_visual_resolution(tmp_path: Path) -> None:
    ass_path = tmp_path / "output" / "subtitles.ass"
    words = [
        WordTiming("hola", 0.0, 0.4),
        WordTiming("mundo", 0.4, 0.8),
        WordTiming("cruel", 0.8, 1.2),
    ]
    build_ass_subtitles(words, ass_path, chunk_size=3)
    text = ass_path.read_text(encoding="utf-8")
    assert "PlayResX: 1080" in text
    assert "PlayResY: 1920" in text
    assert r"{\c&H0000FFFF&\fscx108\fscy108}HOLA{\r}" in text
    assert r"{\c&H00FFFFFF&\fscx100\fscy100}MUNDO" in text

    proj = tmp_path / "Proj"
    (proj / "video" / "keyframes").mkdir(parents=True)
    (proj / "video" / "keyframes" / "S_01_start.png").write_bytes(b"png")
    (proj / "video" / "keyframes" / "S_01_end.png").write_bytes(b"png")
    (proj / "video" / "S_01.mp4").write_bytes(b"mp4")
    (proj / "video" / "keyframes" / "S_02_start.png").write_bytes(b"png")

    paths = WorkspacePaths.resolve(work_dir=proj)
    assets = resolve_visual_assets(paths)
    assert len(assets) == 2
    assert assets[0].scene_id == "S_01" and assets[0].is_video is True
    assert assets[1].scene_id == "S_02" and assets[1].is_video is False

    cmd = build_montage_command(
        ffmpeg_bin="ffmpeg",
        assets=assets,
        durations={"S_01": 4.0, "S_02": 4.0},
        voiceover_mp3=tmp_path / "voice.mp3",
        subtitles_ass=ass_path,
        output_master=tmp_path / "master.mp4",
        total_voice_duration=8.0,
        music_mp3=None,
        sfx_files=None,
        clip_durations={"S_01": 5.0},
    )
    joined = " ".join(cmd)
    assert "setpts=0.8000*PTS" in joined
    assert "zoompan=" in joined
    assert "libx264" in joined


def test_gates_4_and_5_dry_run_plan(tmp_path: Path) -> None:
    proj = tmp_path / "ProjFull"
    (proj / "prompts").mkdir(parents=True)
    (proj / "audio").mkdir(parents=True)
    (proj / "prompts" / "character_sheets.md").write_text(
        "## 1. A\n- **ID:** `CHAR_01`\n### Prompt de Generación\n`A`\n",
        encoding="utf-8",
    )
    (proj / "prompts" / "scene_keyframes_9x16.md").write_text(
        "### Escena S_01\n#### Keyframe Inicial Prompt (9:16)\n`Start`\n#### Motion Prompt (Veo)\n`Move`\n",
        encoding="utf-8",
    )
    (proj / "audio" / "sound_script.md").write_text(
        "#### [00:00] ESCENA S_01\n- **Texto con Puntuación Rítmica:** Hola\n## 2. Música\n```text\nAmbient\n```\n",
        encoding="utf-8",
    )

    paths = WorkspacePaths.resolve(work_dir=proj)
    orch = PipelineOrchestrator()
    assert orch.available_numbers() == [1, 2, 3, 4, 5]

    plans = orch.plan(paths, [1, 2, 3, 4, 5], ExecutionContext())
    assert len(plans) == 5
    assert plans[3].gate_number == 4
    assert plans[4].gate_number == 5
    assert plans[4].pending_count == 2


def test_gate4_music_uses_flow_music_executor(tmp_path: Path, monkeypatch) -> None:
    from datetime import datetime, timezone
    from veoai_auto.accounts.failover import FlowFailoverExecutor
    from veoai_auto.accounts.pool import AccountPoolManager
    from veoai_auto.accounts.store import AccountPoolStore
    from veoai_auto.flow.adapter import FlowResult, MusicRequest
    from veoai_auto.gates.gate4_audio import Gate4Audio

    monkeypatch.setenv("VEOAI_HOME", str(tmp_path / ".veoai"))
    proj = tmp_path / "ProjMusic"
    (proj / "audio").mkdir(parents=True)
    (proj / "audio" / "sound_script.md").write_text(
        "#### [00:00] ESCENA S_01\n- **Texto con Puntuación Rítmica:** Hola\n"
        "## 2. Música\n```text\nDark ambient pulse\n```\n",
        encoding="utf-8",
    )
    paths = WorkspacePaths.resolve(work_dir=proj)

    store = AccountPoolStore(tmp_path / "pool.json")
    mgr = AccountPoolManager(store=store, profiles_dir=tmp_path / "profiles")
    mgr.add_account("acc1", now=datetime(2026, 11, 27, 10, 0, tzinfo=timezone.utc))

    music_calls: list[str] = []

    class FakeMusicSession:
        def __init__(self, acc):
            self.account = acc

        def sync_credits(self):
            return 50

        def generate_music(self, req: MusicRequest) -> FlowResult:
            music_calls.append(req.prompt)
            req.output_path.parent.mkdir(parents=True, exist_ok=True)
            req.output_path.write_bytes(b"MP3_FLOW_MUSIC")
            return FlowResult(output_path=req.output_path, account_id=self.account.account_id)

        def generate_image(self, req):
            raise NotImplementedError

        def generate_video(self, req):
            raise NotImplementedError

        def close(self):
            pass

    class FakeMusicAdapter:
        def open_session(self, acc, headless: bool = True):
            return FakeMusicSession(acc)

        def interactive_login(self, acc, target_url=None):
            pass

        def close_all(self):
            pass

    executor = FlowFailoverExecutor(mgr, FakeMusicAdapter())
    res = Gate4Audio().run(paths, ExecutionContext(executor=executor, audio_step="music"))
    assert res.generated_count == 1
    assert music_calls == ["Dark ambient pulse"]
    assert (paths.audio_dir / "music_lyria.mp3").read_bytes() == b"MP3_FLOW_MUSIC"


def test_normalize_audio_loudness_two_pass(tmp_path: Path, monkeypatch) -> None:
    import subprocess
    from veoai_auto.media.ffmpeg_ops import normalize_audio_loudness

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if "-f" in cmd and "null" in cmd:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout="",
                stderr=(
                    '{\n'
                    '  "input_i" : "-19.29",\n'
                    '  "input_tp" : "-6.07",\n'
                    '  "input_lra" : "6.20",\n'
                    '  "input_thresh" : "-29.50",\n'
                    '  "target_offset" : "0.42"\n'
                    '}\n'
                ),
            )
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    in_mp4 = tmp_path / "raw.mp4"
    out_mp4 = tmp_path / "master.mp4"
    in_mp4.write_bytes(b"mp4")

    normalize_audio_loudness("ffmpeg", in_mp4, out_mp4)
    assert len(calls) == 2
    assert "loudnorm=I=-14.0:TP=-1.5:LRA=11.0:print_format=json" in calls[0]
    assert "-c:v" in calls[1] and "copy" in calls[1]
    pass2_str = " ".join(calls[1])
    assert "measured_I=-19.29" in pass2_str
    assert "measured_TP=-6.07" in pass2_str
    assert "linear=true" in pass2_str


def test_spelling_shield_srt_and_clean_long_form_montage(tmp_path: Path) -> None:
    from veoai_auto.media.ffmpeg_ops import (
        VisualAsset,
        WordTiming,
        apply_spelling_correction,
        build_srt_subtitles,
        build_spelling_context,
    )

    proj = tmp_path / "EP-002"
    (proj / "audio").mkdir(parents=True)
    (proj / "video").mkdir(parents=True)
    (proj / "output").mkdir(parents=True)
    (proj / "audio" / "sound_script_long.md").write_text(
        '#### [00:00] ESCENA L_01\n> "En el laboratorio de Kózyrev en Dikson ocurrió algo."\n',
        encoding="utf-8",
    )
    paths = WorkspacePaths.resolve(work_dir=proj)
    ctx = build_spelling_context(paths)

    # Alineación fonética determinista y nombres propios desde el guion del proyecto
    assert apply_spelling_correction("cosirev", ctx) == "Kózyrev"
    assert apply_spelling_correction("dixon", ctx) == "Dikson"
    assert apply_spelling_correction("horisonte", ctx) == "horizonte"
    assert apply_spelling_correction("ultimo", ctx) == "último"

    # Generación de subtitles.srt con corrección de frases
    srt_path = proj / "output" / "subtitles.srt"
    words = [
        WordTiming(word="Un", start=0.0, end=0.4),
        WordTiming(word="sobresellado", start=0.4, end=1.0),
        WordTiming(word="en", start=1.0, end=1.2),
        WordTiming(word="Dikson.", start=1.2, end=1.8),
    ]
    build_srt_subtitles(words, srt_path, chunk_size=6)
    srt_content = srt_path.read_text(encoding="utf-8")
    assert "00:00:00,000 --> 00:00:01,800" in srt_content
    assert "sobre sellado" in srt_content

    # Montaje largo (landscape=True): limpio por defecto (sin filtro ass=), 4px trim en mp4 y 4-way Ken Burns en png
    clip = proj / "video" / "L_01.mp4"
    img = proj / "video" / "L_02.png"
    voice = proj / "audio" / "voiceover_master.mp3"
    ass = proj / "output" / "subtitles.ass"
    clip.write_bytes(b"mp4")
    img.write_bytes(b"png")
    voice.write_bytes(b"mp3")
    ass.write_text("[Script Info]\n", encoding="utf-8")

    cmd_clean = build_montage_command(
        ffmpeg_bin="ffmpeg",
        assets=[
            VisualAsset("L_01", clip, True),
            VisualAsset("L_02", img, False),
        ],
        durations={"L_01": 4.0, "L_02": 4.0},
        voiceover_mp3=voice,
        subtitles_ass=ass,
        output_master=proj / "output" / "EP-002_Master.mp4",
        total_voice_duration=8.0,
        clip_durations={"L_01": 5.0},
        landscape=True,
    )
    joined_clean = " ".join(cmd_clean)
    assert "crop=iw-8:ih-8:4:4" in joined_clean
    assert "ass=" not in joined_clean
    assert "-map [vbase]" in joined_clean
    assert "zoompan=" in joined_clean
    assert "trim=duration=4.0000,setpts=PTS-STARTPTS[v1]" in joined_clean

    # Con burn_subs=True explícito en largo sí quema subtítulos
    cmd_burn = build_montage_command(
        ffmpeg_bin="ffmpeg",
        assets=[VisualAsset("L_01", clip, True)],
        durations={"L_01": 4.0},
        voiceover_mp3=voice,
        subtitles_ass=ass,
        output_master=proj / "output" / "EP-002_Master.mp4",
        total_voice_duration=4.0,
        clip_durations={"L_01": 5.0},
        landscape=True,
        burn_subs=True,
    )
    assert "ass=" in " ".join(cmd_burn)

    # Mezcla de audio nativo de clips .mp4 (volume=0.30, afade y adelay) vs --no-clip-audio
    cmd_clip_audio = build_montage_command(
        ffmpeg_bin="ffmpeg",
        assets=[VisualAsset("L_01", clip, True)],
        durations={"L_01": 4.0},
        voiceover_mp3=voice,
        subtitles_ass=ass,
        output_master=proj / "output" / "EP-002_Master.mp4",
        total_voice_duration=4.0,
        clip_durations={"L_01": 5.0},
        landscape=True,
        clip_audio_scenes={"L_01"},
        keep_clip_audio=True,
    )
    joined_clip_audio = " ".join(cmd_clip_audio)
    assert "[0:a]aformat=channel_layouts=stereo,volume=0.30" in joined_clip_audio
    assert "afade=t=in:st=0:d=0.300" in joined_clip_audio
    assert "[clipa0]" in joined_clip_audio
    assert "amix=inputs=2" in joined_clip_audio

    cmd_no_clip_audio = build_montage_command(
        ffmpeg_bin="ffmpeg",
        assets=[VisualAsset("L_01", clip, True)],
        durations={"L_01": 4.0},
        voiceover_mp3=voice,
        subtitles_ass=ass,
        output_master=proj / "output" / "EP-002_Master.mp4",
        total_voice_duration=4.0,
        clip_durations={"L_01": 5.0},
        landscape=True,
        clip_audio_scenes={"L_01"},
        keep_clip_audio=False,
    )
    assert "[clipa0]" not in " ".join(cmd_no_clip_audio)

