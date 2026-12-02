"""Compuerta 5 — Subtítulos dinámicos ASS y Montaje Maestro FFmpeg."""

from __future__ import annotations

import sys
from typing import List

from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.gates.base import (
    ExecutionContext,
    GateItemResult,
    GatePlan,
    GateResult,
    PlannedItem,
    is_cached,
)
from veoai_auto.media.ffmpeg_ops import render_master_video, transcribe_to_ass


class Gate5Montage:
    gate_number = 5
    name = "Subtítulos y Montaje"

    def validate_inputs(self, paths: WorkspacePaths) -> List[str]:
        return paths.validate_gate_inputs([5])

    def plan(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GatePlan:
        subs_out = paths.output_dir / "subtitles.ass"
        master_out = paths.output_dir / f"{paths.project_name}_Master.mp4"
        return GatePlan(
            gate_number=self.gate_number,
            name=self.name,
            items=[
                PlannedItem(
                    item_id="subtitles",
                    output_path=subs_out,
                    cached=is_cached(subs_out, force=ctx.force),
                    description="Transcripción palabra por palabra (.ass)",
                ),
                PlannedItem(
                    item_id="master_video",
                    output_path=master_out,
                    cached=is_cached(master_out, force=ctx.force),
                    description="Render final FFmpeg (_Master.mp4)",
                ),
            ],
        )

    def run(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GateResult:
        paths.ensure_output_dirs()
        results: List[GateItemResult] = []
        landscape = ctx.is_long_form or paths.is_long_form_project()
        voiceover = paths.audio_dir / "voiceover_master.mp3"
        subs_out = paths.output_dir / "subtitles.ass"
        master_out = paths.output_dir / f"{paths.project_name}_Master.mp4"

        if is_cached(subs_out, force=ctx.force):
            results.append(
                GateItemResult(item_id="subtitles", status="CACHED", output_path=subs_out)
            )
        else:
            print(
                "[Compuerta 5] Transcribiendo subtítulos palabra por palabra con faster-whisper...",
                file=sys.stderr,
                flush=True,
            )
            if landscape:
                transcribe_to_ass(voiceover, subs_out, landscape=True)
            else:
                transcribe_to_ass(voiceover, subs_out)
            print("[Compuerta 5] ✓ subtitles.ass generado.", file=sys.stderr, flush=True)
            results.append(
                GateItemResult(item_id="subtitles", status="GENERATED", output_path=subs_out)
            )

        if is_cached(master_out, force=ctx.force):
            results.append(
                GateItemResult(item_id="master_video", status="CACHED", output_path=master_out)
            )
        else:
            print(
                f"[Compuerta 5] Renderizando {master_out.name} con FFmpeg...",
                file=sys.stderr,
                flush=True,
            )
            if landscape:
                render_master_video(paths, master_out, subs_out, landscape=True)
            else:
                render_master_video(paths, master_out, subs_out)
            print(f"[Compuerta 5] ✓ {master_out.name} completado.", file=sys.stderr, flush=True)
            results.append(
                GateItemResult(
                    item_id="master_video", status="GENERATED", output_path=master_out
                )
            )

        return GateResult(gate_number=self.gate_number, name=self.name, results=results)

