"""Compuerta 3 — Animación de escenas en Google Flow (Video / Veo)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

from veoai_auto.core.errors import FlowExecutionError
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.flow.adapter import VideoRequest
from veoai_auto.gates.base import (
    ExecutionContext,
    GateItemResult,
    GatePlan,
    GateResult,
    PlannedItem,
    is_cached,
)
from veoai_auto.parsers.keyframes import parse_scene_keyframes


class Gate3Video:
    gate_number = 3
    name = "Animación de Video"

    def _find_start_frame(self, paths: WorkspacePaths, scene_id: str) -> Optional[Path]:
        candidates = (
            paths.keyframes_dir / f"{scene_id}_start.png",
            paths.video_dir / f"{scene_id}.png",
            paths.input_root / "video" / "keyframes" / f"{scene_id}_start.png",
            paths.input_root / "video" / f"{scene_id}.png",
        )
        for cand in candidates:
            if cand.exists() and cand.stat().st_size > 0:
                return cand.resolve()
        return None

    def validate_inputs(self, paths: WorkspacePaths) -> List[str]:
        return paths.validate_gate_inputs([3])

    def plan(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GatePlan:
        scenes = parse_scene_keyframes(paths.scene_keyframes)
        planned: List[PlannedItem] = []
        for scene in scenes:
            if not ctx.should_run_scene(scene.scene_id):
                continue
            if not scene.motion_prompt:
                continue
            out_mp4 = paths.video_dir / f"{scene.scene_id}.mp4"
            planned.append(
                PlannedItem(
                    item_id=scene.scene_id,
                    output_path=out_mp4,
                    cached=is_cached(out_mp4, force=ctx.effective_force_for_scene(scene.scene_id)),
                    estimated_credits=10,
                    description=f"Video {scene.flow_mode} (modo={ctx.video_mode.value})",
                )
            )
        return GatePlan(gate_number=self.gate_number, name=self.name, items=planned)

    def run(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GateResult:
        if ctx.executor is None:
            raise RuntimeError("Se requiere FlowFailoverExecutor para ejecutar Compuerta 3.")

        paths.ensure_output_dirs()
        scenes = parse_scene_keyframes(paths.scene_keyframes)
        results: List[GateItemResult] = []

        for scene in scenes:
            if not ctx.should_run_scene(scene.scene_id):
                continue
            if not scene.motion_prompt:
                continue

            out_mp4 = paths.video_dir / f"{scene.scene_id}.mp4"
            if is_cached(out_mp4, force=ctx.effective_force_for_scene(scene.scene_id)):
                results.append(
                    GateItemResult(
                        item_id=scene.scene_id,
                        status="CACHED",
                        output_path=out_mp4,
                    )
                )
                continue

            start_frame = self._find_start_frame(paths, scene.scene_id)
            if start_frame is None:
                results.append(
                    GateItemResult(
                        item_id=scene.scene_id,
                        status="FAILED",
                        output_path=out_mp4,
                        message="Falta keyframe inicial; montaje usará fallback si aplica.",
                    )
                )
                continue

            end_frame: Optional[Path] = None
            if scene.flow_mode == "Start-to-End":
                for cand_end in (
                    paths.keyframes_dir / f"{scene.scene_id}_end.png",
                    paths.input_root / "video" / "keyframes" / f"{scene.scene_id}_end.png",
                ):
                    if cand_end.exists() and cand_end.stat().st_size > 0:
                        end_frame = cand_end.resolve()
                        break

            req = VideoRequest(
                prompt=scene.motion_prompt,
                output_path=out_mp4,
                aspect_ratio=ctx.video_aspect_ratio,
                video_mode=ctx.video_mode,
                resolution=ctx.video_resolution,
                start_frame=start_frame,
                end_frame=end_frame,
                variations=1,
                flow_project_name=f"{paths.project_name} - C3 Videos",
                collection_name=scene.scene_id,
            )
            try:
                eff_model = req.resolved_model_name()
                print(
                    f"[Compuerta 3] Generando {scene.scene_id}.mp4 ({eff_model})...",
                    file=sys.stderr,
                    flush=True,
                )
                res = ctx.executor.execute(
                    lambda session, _acc, r=req: session.generate_video(r),
                    estimated_credits=10,
                    operation_name="video",
                    model_name=eff_model,
                    project_name=paths.project_name,
                    is_regeneration=out_mp4.exists(),
                )
                print(
                    f"[Compuerta 3] ✓ {scene.scene_id}.mp4 completado (cuenta: {res.account_id}).",
                    file=sys.stderr,
                    flush=True,
                )
                results.append(
                    GateItemResult(
                        item_id=scene.scene_id,
                        status="GENERATED",
                        output_path=res.output_path,
                        account_id=res.account_id,
                    )
                )
            except FlowExecutionError as exc:
                results.append(
                    GateItemResult(
                        item_id=scene.scene_id,
                        status="FAILED",
                        output_path=out_mp4,
                        message=f"Falló en Flow ({exc}); el montaje usará Ken Burns 2.5D como fallback.",
                    )
                )

        return GateResult(gate_number=self.gate_number, name=self.name, results=results)

