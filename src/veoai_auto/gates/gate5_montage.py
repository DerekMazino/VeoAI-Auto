"""Compuerta 5 — Subtítulos dinámicos ASS/SRT con blindaje ortográfico y Montaje Maestro FFmpeg."""

from __future__ import annotations

import inspect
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
from veoai_auto.media.thumbnails import (
    generate_project_thumbnails,
    parse_long_thumbnail_variants,
    parse_short_thumbnail_variant,
)


def _has_thumbnail_inputs(paths: WorkspacePaths, thumbnail_source: str) -> bool:
    """Retorna True si existen keyframes locales o prompts para generar portadas."""
    for d in (paths.keyframes_dir, paths.input_root / "video" / "keyframes", paths.video_dir):
        if d.exists() and any(p.is_file() and p.stat().st_size > 0 for p in d.glob("*.png")):
            return True
    if thumbnail_source == "flow" and paths.thumbnail_prompts and paths.thumbnail_prompts.exists():
        return True
    return False


class Gate5Montage:
    gate_number = 5
    name = "Subtítulos y Montaje"

    def validate_inputs(self, paths: WorkspacePaths) -> List[str]:
        return paths.validate_gate_inputs([5])

    def plan(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GatePlan:
        landscape = ctx.is_long_form or paths.is_long_form_project()
        subs_out = paths.output_dir / "subtitles.ass"
        srt_out = paths.output_dir / "subtitles.srt" if landscape else None
        master_out = paths.output_dir / f"{paths.project_name}_Master.mp4"
        subs_cached = is_cached(subs_out, force=ctx.force) and (
            srt_out is None or is_cached(srt_out, force=ctx.force)
        )
        effective_burn = (not landscape) if ctx.burn_subs is None else ctx.burn_subs
        step = (ctx.montage_step or "all").lower()
        items: List[PlannedItem] = []
        if step in ("all", "subtitles"):
            items.append(
                PlannedItem(
                    item_id="subtitles",
                    output_path=srt_out or subs_out,
                    cached=subs_cached,
                    description=(
                        "Transcripción con blindaje ortográfico (.srt + .ass)"
                        if landscape
                        else "Transcripción palabra por palabra (.ass)"
                    ),
                )
            )
        if step in ("all", "render"):
            items.append(
                PlannedItem(
                    item_id="master_video",
                    output_path=master_out,
                    cached=is_cached(master_out, force=ctx.force),
                    description=(
                        "Render final FFmpeg (_Master.mp4 con subtítulos quemados)"
                        if effective_burn
                        else "Render final FFmpeg (_Master.mp4 limpio sin subtítulos quemados)"
                    ),
                )
            )
        if step == "thumbnails" or (
            step == "all" and _has_thumbnail_inputs(paths, ctx.thumbnail_source)
        ):
            thumb_plans = (
                parse_long_thumbnail_variants(paths)
                if landscape
                else [parse_short_thumbnail_variant(paths)]
            )
            for tp in thumb_plans:
                items.append(
                    PlannedItem(
                        item_id=f"thumbnail_{tp.variant_id}",
                        output_path=tp.output_path,
                        cached=is_cached(tp.output_path, force=ctx.force),
                        estimated_credits=0,
                        description=f"Portada {tp.fmt} ({ctx.thumbnail_source})",
                    )
                )
        return GatePlan(
            gate_number=self.gate_number,
            name=self.name,
            items=items,
        )

    def run(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GateResult:
        paths.ensure_output_dirs()
        results: List[GateItemResult] = []
        landscape = ctx.is_long_form or paths.is_long_form_project()
        effective_burn = (not landscape) if ctx.burn_subs is None else ctx.burn_subs
        voiceover = paths.audio_dir / "voiceover_master.mp3"
        subs_out = paths.output_dir / "subtitles.ass"
        srt_out = paths.output_dir / "subtitles.srt" if landscape else None
        master_out = paths.output_dir / f"{paths.project_name}_Master.mp4"

        step = (ctx.montage_step or "all").lower()
        subs_cached = is_cached(subs_out, force=ctx.force) and (
            srt_out is None or is_cached(srt_out, force=ctx.force)
        )
        if step in ("all", "subtitles"):
            if subs_cached:
                results.append(
                    GateItemResult(item_id="subtitles", status="CACHED", output_path=subs_out)
                )
            else:
                extra = " + subtitles.srt" if srt_out else ""
                print(
                    f"[Compuerta 5] Transcribiendo subtítulos ({ctx.whisper_model}) con blindaje ortográfico{extra}...",
                    file=sys.stderr,
                    flush=True,
                )
                sig = inspect.signature(transcribe_to_ass)
                kwargs = {}
                if "landscape" in sig.parameters:
                    kwargs["landscape"] = landscape
                if "output_srt" in sig.parameters:
                    kwargs["output_srt"] = srt_out
                if "paths" in sig.parameters:
                    kwargs["paths"] = paths
                if "whisper_model" in sig.parameters:
                    kwargs["whisper_model"] = ctx.whisper_model
                transcribe_to_ass(voiceover, subs_out, **kwargs)
                print(
                    f"[Compuerta 5] ✓ subtitles.ass{extra} generado.",
                    file=sys.stderr,
                    flush=True,
                )
                results.append(
                    GateItemResult(item_id="subtitles", status="GENERATED", output_path=subs_out)
                )

        if step in ("all", "render"):
            if is_cached(master_out, force=ctx.force):
                results.append(
                    GateItemResult(item_id="master_video", status="CACHED", output_path=master_out)
                )
            else:
                burn_label = "subtítulos quemados" if effective_burn else "máster limpio sin subtítulos"
                print(
                    f"[Compuerta 5] Renderizando {master_out.name} con FFmpeg ({burn_label}, -14 LUFS)...",
                    file=sys.stderr,
                    flush=True,
                )
                rsig = inspect.signature(render_master_video)
                rkwargs = {}
                if "landscape" in rsig.parameters:
                    rkwargs["landscape"] = landscape
                if "burn_subs" in rsig.parameters:
                    rkwargs["burn_subs"] = effective_burn
                if "keep_clip_audio" in rsig.parameters:
                    rkwargs["keep_clip_audio"] = ctx.keep_clip_audio
                render_master_video(paths, master_out, subs_out, **rkwargs)
                print(f"[Compuerta 5] ✓ {master_out.name} completado.", file=sys.stderr, flush=True)
                results.append(
                    GateItemResult(
                        item_id="master_video", status="GENERATED", output_path=master_out
                    )
                )

        if step == "thumbnails" or (
            step == "all" and _has_thumbnail_inputs(paths, ctx.thumbnail_source)
        ):
            print(
                f"[Compuerta 5] Generando portadas ({'16:9 A/B/C' if landscape else '9:16 Short'}, fuente={ctx.thumbnail_source})...",
                file=sys.stderr,
                flush=True,
            )
            try:
                thumb_results = generate_project_thumbnails(
                    paths,
                    is_long_form=landscape,
                    source=ctx.thumbnail_source,
                    engine=ctx.thumbnail_engine,
                    force=ctx.force,
                    executor=ctx.executor if ctx.thumbnail_source == "flow" else None,
                    on_progress=lambda msg: print(f"[Compuerta 5] {msg}", file=sys.stderr, flush=True),
                )
                for tr in thumb_results:
                    results.append(
                        GateItemResult(
                            item_id=f"thumbnail_{tr.variant_id}",
                            status="CACHED" if tr.cached else "GENERATED",
                            output_path=tr.output_path,
                        )
                    )
            except FileNotFoundError as exc:
                results.append(
                    GateItemResult(
                        item_id="thumbnails",
                        status="FAILED" if step == "thumbnails" else "SKIPPED",
                        message=str(exc),
                    )
                )

        return GateResult(gate_number=self.gate_number, name=self.name, results=results)
