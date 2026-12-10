"""Compuerta 4 — Pipeline Sonoro (Vertex AI Lyria, SFX y Locuciones)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Dict, List

from veoai_auto.core.errors import (
    AllAccountsExhaustedError,
    AllAccountsNeedAuthError,
    FlowExecutionError,
)
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.flow.adapter import MusicRequest
from veoai_auto.gates.base import (
    ExecutionContext,
    GateItemResult,
    GatePlan,
    GateResult,
    PlannedItem,
    is_cached,
)
from veoai_auto.media.audio_engines import (
    concatenate_audio_mp3,
    ensure_mp3_320k,
    generate_sfx_elevenlabs,
    generate_tts_edge,
    generate_tts_elevenlabs,
    has_audio_stream,
    iter_elevenlabs_keys,
    load_or_create_elevenlabs_pool,
    probe_duration_seconds,
    save_elevenlabs_pool,
    slugify_sfx_prompt,
)
from veoai_auto.parsers.sound_script import parse_sound_script


class Gate4Audio:
    gate_number = 4
    name = "Pipeline Sonoro"

    def validate_inputs(self, paths: WorkspacePaths) -> List[str]:
        return paths.validate_gate_inputs([4])

    def plan(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GatePlan:
        spec = parse_sound_script(paths.sound_script)
        planned: List[PlannedItem] = []
        step = ctx.audio_step.lower()

        if step in ("music", "all"):
            tracks = (
                list(spec.music_tracks.items())
                if spec.music_tracks
                else ([("music_lyria", spec.lyria_prompt)] if spec.lyria_prompt else [])
            )
            for track_name, _prompt in tracks:
                music_out = paths.audio_dir / f"{track_name}.mp3"
                item_id = "music_flow" if track_name == "music_lyria" else track_name
                planned.append(
                    PlannedItem(
                        item_id=item_id,
                        output_path=music_out,
                        cached=is_cached(music_out, force=ctx.force),
                        description=f"Música instrumental Google Flow Music ({track_name})",
                    )
                )

        if step in ("sfx", "all"):
            for cue in spec.sfx_cues:
                sfx_out = paths.sfx_dir / f"{cue.scene_id}_sfx.mp3"
                planned.append(
                    PlannedItem(
                        item_id=f"{cue.scene_id}_sfx",
                        output_path=sfx_out,
                        cached=is_cached(sfx_out, force=ctx.force),
                        description=f"SFX ({cue.prompt[:30]})",
                    )
                )

        if step in ("voices", "all"):
            for scene in spec.scenes:
                v_out = paths.scenes_temp_dir / f"{scene.scene_id}.mp3"
                planned.append(
                    PlannedItem(
                        item_id=f"{scene.scene_id}_voice",
                        output_path=v_out,
                        cached=is_cached(v_out, force=ctx.force),
                        description=f"Locución ({len(scene.clean_text)} chars)",
                    )
                )

        return GatePlan(gate_number=self.gate_number, name=self.name, items=planned)

    def run(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GateResult:
        paths.ensure_output_dirs()
        spec = parse_sound_script(paths.sound_script)
        step = ctx.audio_step.lower()
        results: List[GateItemResult] = []
        pool = load_or_create_elevenlabs_pool(search_root=paths.input_root)

        # 1) Música (Google Flow Music — flowmusic.app, 1 pista Short o 4 actos Long-Form)
        if step in ("music", "all"):
            tracks = (
                list(spec.music_tracks.items())
                if spec.music_tracks
                else ([("music_lyria", spec.lyria_prompt)] if spec.lyria_prompt else [])
            )
            for track_name, track_prompt in tracks:
                music_out = paths.audio_dir / f"{track_name}.mp3"
                item_id = "music_flow" if track_name == "music_lyria" else track_name
                if is_cached(music_out, force=ctx.force):
                    results.append(
                        GateItemResult(item_id=item_id, status="CACHED", output_path=music_out)
                    )
                elif ctx.executor is None:
                    results.append(
                        GateItemResult(
                            item_id=item_id,
                            status="FAILED",
                            output_path=music_out,
                            message="Se requiere FlowFailoverExecutor para generar música en Flow Music.",
                        )
                    )
                else:
                    req_music = MusicRequest(
                        prompt=track_prompt,
                        output_path=music_out,
                        instrumental=True,
                    )
                    try:
                        res_m = ctx.executor.execute(
                            lambda session, _acc, r=req_music: session.generate_music(r),
                            estimated_credits=0,
                            operation_name="music",
                            model_name="Flow Music",
                            project_name=paths.project_name,
                            is_regeneration=music_out.exists(),
                        )
                        if res_m.output_path.suffix.lower() == ".mp3":
                            try:
                                ensure_mp3_320k(res_m.output_path)
                            except Exception:
                                pass
                        results.append(
                            GateItemResult(
                                item_id=item_id,
                                status="GENERATED",
                                output_path=res_m.output_path,
                                account_id=res_m.account_id,
                            )
                        )
                    except (
                        FlowExecutionError,
                        AllAccountsNeedAuthError,
                        AllAccountsExhaustedError,
                    ) as exc:
                        results.append(
                            GateItemResult(
                                item_id=item_id,
                                status="FAILED",
                                output_path=music_out,
                                message=str(exc),
                            )
                        )

        # 2) SFX híbrido (Caché -> Librería local -> ElevenLabs en cascada por todas las keys)
        if step in ("sfx", "all"):
            sfx_keys = iter_elevenlabs_keys(pool, required_chars=40, prefer_free_first=True)
            for cue in spec.sfx_cues:
                sfx_out = paths.sfx_dir / f"{cue.scene_id}_sfx.mp3"
                clip_mp4 = paths.video_dir / f"{cue.scene_id}.mp4"
                if ctx.keep_clip_audio and has_audio_stream(clip_mp4):
                    results.append(
                        GateItemResult(
                            item_id=f"{cue.scene_id}_sfx",
                            status="SKIPPED",
                            message="Escena ya cuenta con audio nativo en el clip .mp4 de Google Flow.",
                        )
                    )
                    continue
                if is_cached(sfx_out, force=ctx.force):
                    results.append(
                        GateItemResult(
                            item_id=f"{cue.scene_id}_sfx", status="CACHED", output_path=sfx_out
                        )
                    )
                    continue

                lib_file = paths.sfx_library_dir / f"{slugify_sfx_prompt(cue.prompt)}.mp3"
                if lib_file.exists() and lib_file.stat().st_size > 0:
                    shutil.copy2(lib_file, sfx_out)
                    results.append(
                        GateItemResult(
                            item_id=f"{cue.scene_id}_sfx",
                            status="GENERATED",
                            output_path=sfx_out,
                            message="Copiado desde sfx_library",
                        )
                    )
                    continue

                if not sfx_keys:
                    results.append(
                        GateItemResult(
                            item_id=f"{cue.scene_id}_sfx",
                            status="SKIPPED",
                            message="Sin API key ElevenLabs disponible para SFX.",
                        )
                    )
                    continue

                last_exc: Optional[Exception] = None
                sfx_ok = False
                for api_key, _ in sfx_keys:
                    try:
                        generate_sfx_elevenlabs(cue.prompt, api_key, lib_file)
                        shutil.copy2(lib_file, sfx_out)
                        results.append(
                            GateItemResult(
                                item_id=f"{cue.scene_id}_sfx",
                                status="GENERATED",
                                output_path=sfx_out,
                            )
                        )
                        sfx_ok = True
                        break
                    except Exception as exc:
                        last_exc = exc

                if not sfx_ok:
                    results.append(
                        GateItemResult(
                            item_id=f"{cue.scene_id}_sfx",
                            status="FAILED",
                            output_path=sfx_out,
                            message=str(last_exc or "Error generando SFX."),
                        )
                    )

        # 3) Locuciones + medición + concatenación
        if step in ("voices", "all") and spec.scenes:
            tts_keys = iter_elevenlabs_keys(
                pool, required_chars=spec.total_characters, prefer_free_first=False
            )
            selected_tts = tts_keys[0] if tts_keys else None
            clip_paths: List[Path] = []
            durations: Dict[str, float] = {}

            for scene in spec.scenes:
                v_out = paths.scenes_temp_dir / f"{scene.scene_id}.mp3"
                if is_cached(v_out, force=ctx.force):
                    results.append(
                        GateItemResult(
                            item_id=f"{scene.scene_id}_voice", status="CACHED", output_path=v_out
                        )
                    )
                else:
                    generated = False
                    if selected_tts is not None:
                        api_key, voice_id = selected_tts
                        try:
                            generate_tts_elevenlabs(
                                scene.clean_text, api_key, voice_id, scene.tone, v_out
                            )
                            generated = True
                        except Exception:
                            generated = False

                    if not generated:
                        generate_tts_edge(scene.clean_text, v_out)

                    results.append(
                        GateItemResult(
                            item_id=f"{scene.scene_id}_voice",
                            status="GENERATED",
                            output_path=v_out,
                        )
                    )

                clip_paths.append(v_out)
                durations[scene.scene_id] = probe_duration_seconds(v_out)

            durations_path = paths.audio_dir / "scene_durations.json"
            durations_path.write_text(json.dumps(durations, indent=2), encoding="utf-8")
            master_voice = paths.audio_dir / "voiceover_master.mp3"
            concatenate_audio_mp3(clip_paths, master_voice)

        save_elevenlabs_pool(pool, search_root=paths.input_root)
        return GateResult(gate_number=self.gate_number, name=self.name, results=results)

