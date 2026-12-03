from datetime import datetime, timezone
from pathlib import Path
from typing import List

from veoai_auto.accounts.failover import FlowFailoverExecutor
from veoai_auto.accounts.pool import AccountPoolManager
from veoai_auto.accounts.store import AccountPoolStore
from veoai_auto.core.models import AccountRecord
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.flow.adapter import AspectRatio, FlowResult, ImageRequest, MusicRequest, VideoRequest
from veoai_auto.gates.base import ExecutionContext
from veoai_auto.gates.orchestrator import PipelineOrchestrator
from veoai_auto.media.ffmpeg_ops import (
    VisualAsset,
    WordTiming,
    build_ass_subtitles,
    build_montage_command,
    resolve_visual_assets,
)
from veoai_auto.parsers.keyframes import parse_scene_keyframes
from veoai_auto.parsers.sound_script import parse_sound_script


class _LongRecordingSession:
    def __init__(self, account: AccountRecord, calls: List[dict]):
        self.account = account
        self.calls = calls

    def sync_credits(self):
        return 1000

    def generate_image(self, req: ImageRequest) -> FlowResult:
        req.output_path.parent.mkdir(parents=True, exist_ok=True)
        req.output_path.write_bytes(b"PNG_LONG")
        self.calls.append({"op": "image", "ar": req.aspect_ratio, "out": req.output_path.name})
        return FlowResult(output_path=req.output_path, account_id=self.account.account_id)

    def generate_video(self, req: VideoRequest) -> FlowResult:
        req.output_path.parent.mkdir(parents=True, exist_ok=True)
        req.output_path.write_bytes(b"MP4_LONG")
        self.calls.append({"op": "video", "ar": req.aspect_ratio, "out": req.output_path.name})
        return FlowResult(output_path=req.output_path, account_id=self.account.account_id)

    def generate_music(self, req: MusicRequest) -> FlowResult:
        req.output_path.parent.mkdir(parents=True, exist_ok=True)
        req.output_path.write_bytes(b"MP3_ACT")
        self.calls.append({"op": "music", "out": req.output_path.name})
        return FlowResult(output_path=req.output_path, account_id=self.account.account_id)


class _LongRecordingAdapter:
    def __init__(self, calls: List[dict]):
        self.calls = calls

    def open_session(self, acc: AccountRecord, headless: bool = True):
        return _LongRecordingSession(acc, self.calls)

    def interactive_login(self, acc: AccountRecord):
        pass

    def close_all(self):
        pass


def test_long_form_paths_parsers_gates_and_ffmpeg(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VEOAI_HOME", str(tmp_path / ".veoai"))
    ep = tmp_path / "EP-001"
    (ep / "prompts").mkdir(parents=True)
    (ep / "audio").mkdir(parents=True)

    (ep / "prompts" / "scene_keyframes_16x9.md").write_text(
        """# SCENE KEYFRAMES & MOTION PLAN 16:9 — EP-001

### Escena L_01
- **Acto:** ACT_1
- **Visual Tier:** HERO_VEO
- **Modo Flow:** 1 Keyframe
- **Keyframe Inicial Prompt (16:9):**
`Wide 16:9 shot of Soviet polar station`
- **Motion Prompt (Veo):**
`Slow aerial push-in over ice`

### Escena L_02
- **Acto:** ACT_1
- **Visual Tier:** STATIC_25D
- **Modo Flow:** Static 2.5D
- **Keyframe Inicial Prompt (16:9):**
`Archival desk with radio logs`
- **Ken Burns 2.5D Directive:** `slow_zoom_in_1.08x | duration_match_voice`
""",
        encoding="utf-8",
    )

    long_voice = "Texto narrado suficientemente largo para superar el tope de shorts. " * 25
    assert len(long_voice) > 1100

    (ep / "audio" / "sound_script_long.md").write_text(
        f"""# GUION TÉCNICO DE AUDIO (LONG-FORM 16:9) — EP-001

## 1. LOCUCIÓN RÍTMICA POR ESCENA

#### [00:00 - 00:20] ESCENA L_01
- **Acto:** ACT_1 | **Tono / Modulación:** mysterious, ominous
- **Texto con Puntuación Rítmica:**
> {long_voice}

#### [00:20 - 00:40] ESCENA L_02
- **Acto:** ACT_1 | **Tono / Modulación:** analytical, clinical
- **Texto con Puntuación Rítmica:**
> Segunda escena de archivo documental..

## 2. DISEÑO MUSICAL EVOLUTIVO POR ACTOS

### 2.1 Acto I — `music_act_1.mp3`
```text
72 BPM, D minor, dark documentary score, no vocals
```

### 2.2 Acto II — `music_act_2.mp3`
```text
76 BPM, D minor, investigative synth pulse, no vocals
```

### 2.3 Acto III — `music_act_3.mp3`
```text
80 BPM, C minor, swelling sub-bass tension, no vocals
```

### 2.4 Acto IV — `music_act_4.mp3`
```text
68 BPM, E minor, melancholic cello decay, no vocals
```

## 3. MAPA DE EFECTOS DE SONIDO (SFX)
- **L_01 (00:02):** `[SFX: deep sub-bass impact]`
""",
        encoding="utf-8",
    )

    paths = WorkspacePaths.resolve(work_dir=ep)
    assert paths.is_long_form_project() is True
    assert paths.scene_keyframes.name == "scene_keyframes_16x9.md"
    assert paths.sound_script.name == "sound_script_long.md"

    kf = parse_scene_keyframes(paths.scene_keyframes)
    assert [s.scene_id for s in kf] == ["L_01", "L_02"]
    assert kf[0].visual_tier == "HERO_VEO"
    assert kf[1].visual_tier == "STATIC_25D"
    assert kf[1].motion_prompt is None
    assert "slow_zoom_in" in (kf[1].ken_burns_directive or "")

    ss = parse_sound_script(paths.sound_script)
    assert ss.total_characters > 1100
    assert sorted(ss.music_tracks.keys()) == [
        "music_act_1",
        "music_act_2",
        "music_act_3",
        "music_act_4",
    ]
    assert ss.scenes[0].tone == "mysterious, ominous"

    store = AccountPoolStore(tmp_path / "pool.json")
    mgr = AccountPoolManager(store=store, profiles_dir=tmp_path / "profiles")
    mgr.add_account("flow_main", plan="pro", reserved_for_long_form=True, now=datetime.now(timezone.utc))

    calls: List[dict] = []
    ctx = ExecutionContext(
        executor=FlowFailoverExecutor(mgr, _LongRecordingAdapter(calls), allow_reserved=True),
        keyframe_aspect_ratio=AspectRatio.LANDSCAPE,
        video_aspect_ratio=AspectRatio.LANDSCAPE,
        is_long_form=True,
    )
    orch = PipelineOrchestrator()
    res_23 = orch.run(paths, [2, 3], ctx)
    assert res_23[0].generated_count == 2
    assert res_23[1].generated_count == 1  # Solo L_01 (HERO_VEO); L_02 es STATIC_25D
    assert all(c["ar"] == AspectRatio.LANDSCAPE for c in calls)

    res_4 = orch.run(paths, [4], ExecutionContext(executor=ctx.executor, audio_step="music", is_long_form=True))[0]
    assert res_4.generated_count == 4
    for i in range(1, 5):
        assert (paths.audio_dir / f"music_act_{i}.mp3").exists()

    assets = resolve_visual_assets(paths)
    assert [(a.scene_id, a.is_video) for a in assets] == [("L_01", True), ("L_02", False)]

    ass_path = build_ass_subtitles([WordTiming("Hola", 0.0, 0.5)], paths.output_dir / "subs.ass", landscape=True)
    ass_txt = ass_path.read_text(encoding="utf-8")
    assert "PlayResX: 1920" in ass_txt
    assert "PlayResY: 1080" in ass_txt

    vo = paths.audio_dir / "voiceover_master.mp3"
    vo.write_bytes(b"VO")
    cmd = build_montage_command(
        ffmpeg_bin="ffmpeg",
        assets=assets,
        durations={"L_01": 8.0, "L_02": 6.0},
        voiceover_mp3=vo,
        subtitles_ass=ass_path,
        output_master=paths.output_dir / "EP-001_Master.mp4",
        total_voice_duration=14.0,
        landscape=True,
        music_tracks=[paths.audio_dir / f"music_act_{i}.mp3" for i in range(1, 5)],
    )
    joined = " ".join(cmd)
    assert "scale=1920:1080" in joined
    assert "s=1920x1080" in joined
    assert "concat=n=4:v=0:a=1" in joined

    # Validar que state.json en formato largo acepte STATIC_25D sin motion_prompt y >1100 chars
    (ep / "state.json").write_text(
        '{"project_config": {"format": "long_form"}}',
        encoding="utf-8",
    )
    assert paths.validate_gate_inputs([2, 3, 4]) == []

