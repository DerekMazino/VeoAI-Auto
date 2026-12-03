"""Compuerta 2 — Generación de keyframes iniciales y finales con consistencia visual."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import List

from veoai_auto.core.errors import FlowExecutionError
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.flow.adapter import ImageRequest
from veoai_auto.gates.base import (
    ExecutionContext,
    GateItemResult,
    GatePlan,
    GateResult,
    PlannedItem,
    is_cached,
)
from veoai_auto.parsers.keyframes import SceneKeyframeSpec, parse_scene_keyframes


class Gate2Keyframes:
    gate_number = 2
    name = "Keyframes de Escena"

    def _resolve_refs(
        self, paths: WorkspacePaths, scene: SceneKeyframeSpec
    ) -> tuple[List[Path], List[str]]:
        found: List[Path] = []
        missing: List[str] = []
        for ref_id in scene.refs:
            resolved = paths.resolve_local_reference(ref_id)
            if resolved is not None:
                found.append(resolved)
            else:
                missing.append(ref_id)
        return found, missing

    def validate_inputs(self, paths: WorkspacePaths) -> List[str]:
        return paths.validate_gate_inputs([2])

    def plan(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GatePlan:
        scenes = parse_scene_keyframes(paths.scene_keyframes)
        planned: List[PlannedItem] = []

        for scene in scenes:
            if not ctx.should_run_scene(scene.scene_id):
                continue
            force_scene = ctx.effective_force_for_scene(scene.scene_id)
            start_out = paths.keyframes_dir / f"{scene.scene_id}_start.png"
            planned.append(
                PlannedItem(
                    item_id=f"{scene.scene_id}_start",
                    output_path=start_out,
                    cached=is_cached(start_out, force=force_scene),
                    estimated_credits=0,
                    description=f"Keyframe inicial ({ctx.keyframe_aspect_ratio.value})",
                )
            )
            if scene.flow_mode == "Start-to-End" and scene.end_prompt:
                end_out = paths.keyframes_dir / f"{scene.scene_id}_end.png"
                planned.append(
                    PlannedItem(
                        item_id=f"{scene.scene_id}_end",
                        output_path=end_out,
                        cached=is_cached(end_out, force=force_scene),
                        estimated_credits=0,
                        description=f"Keyframe final ({ctx.keyframe_aspect_ratio.value})",
                    )
                )
        return GatePlan(gate_number=self.gate_number, name=self.name, items=planned)

    def run(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GateResult:
        if ctx.executor is None:
            raise RuntimeError("Se requiere FlowFailoverExecutor para ejecutar Compuerta 2.")

        paths.ensure_output_dirs()
        scenes = parse_scene_keyframes(paths.scene_keyframes)
        results: List[GateItemResult] = []

        for scene in scenes:
            if not ctx.should_run_scene(scene.scene_id):
                continue
            force_scene = ctx.effective_force_for_scene(scene.scene_id)
            refs, missing_refs = self._resolve_refs(paths, scene)
            start_out = paths.keyframes_dir / f"{scene.scene_id}_start.png"
            fallback_copy = paths.video_dir / f"{scene.scene_id}.png"

            if missing_refs and not is_cached(start_out, force=force_scene):
                results.append(
                    GateItemResult(
                        item_id=f"{scene.scene_id}_start",
                        status="FAILED",
                        output_path=start_out,
                        message=(
                            f"Faltan imágenes de referencia locales en disco: {missing_refs}. "
                            "Ejecuta la Compuerta 1 primero para mantener consistencia."
                        ),
                    )
                )
                continue

            if not scene.start_prompt:
                results.append(
                    GateItemResult(
                        item_id=f"{scene.scene_id}_start",
                        status="SKIPPED",
                        message="Sin prompt inicial.",
                    )
                )
                continue

            if is_cached(start_out, force=force_scene):
                results.append(
                    GateItemResult(
                        item_id=f"{scene.scene_id}_start",
                        status="CACHED",
                        output_path=start_out,
                    )
                )
            else:
                req_start = ImageRequest(
                    prompt=scene.start_prompt,
                    output_path=start_out,
                    aspect_ratio=ctx.keyframe_aspect_ratio,
                    reference_images=refs,
                    variations=1,
                    flow_project_name=f"{paths.project_name} - C2 Keyframes",
                )
                try:
                    res = ctx.executor.execute(
                        lambda session, _acc, r=req_start: session.generate_image(r),
                        estimated_credits=0,
                        operation_name="image",
                        model_name="Nano Banana 2.1",
                        project_name=paths.project_name,
                        is_regeneration=start_out.exists(),
                    )
                    results.append(
                        GateItemResult(
                            item_id=f"{scene.scene_id}_start",
                            status="GENERATED",
                            output_path=res.output_path,
                            account_id=res.account_id,
                        )
                    )
                except FlowExecutionError as exc:
                    results.append(
                        GateItemResult(
                            item_id=f"{scene.scene_id}_start",
                            status="FAILED",
                            output_path=start_out,
                            message=str(exc),
                        )
                    )
                    continue

            if start_out.exists() and (not fallback_copy.exists() or force_scene):
                shutil.copy2(start_out, fallback_copy)

            if scene.flow_mode == "Start-to-End" and scene.end_prompt:
                end_out = paths.keyframes_dir / f"{scene.scene_id}_end.png"
                if is_cached(end_out, force=force_scene):
                    results.append(
                        GateItemResult(
                            item_id=f"{scene.scene_id}_end",
                            status="CACHED",
                            output_path=end_out,
                        )
                    )
                else:
                    end_refs = [start_out] + refs if start_out.exists() else refs
                    req_end = ImageRequest(
                        prompt=scene.end_prompt,
                        output_path=end_out,
                        aspect_ratio=ctx.keyframe_aspect_ratio,
                        reference_images=end_refs,
                        variations=1,
                        flow_project_name=f"{paths.project_name} - C2 Keyframes",
                    )
                    try:
                        res_end = ctx.executor.execute(
                            lambda session, _acc, r=req_end: session.generate_image(r),
                            estimated_credits=0,
                            operation_name="image",
                            model_name="Nano Banana 2.1",
                            project_name=paths.project_name,
                            is_regeneration=end_out.exists(),
                        )
                        results.append(
                            GateItemResult(
                                item_id=f"{scene.scene_id}_end",
                                status="GENERATED",
                                output_path=res_end.output_path,
                                account_id=res_end.account_id,
                            )
                        )
                    except FlowExecutionError as exc:
                        results.append(
                            GateItemResult(
                                item_id=f"{scene.scene_id}_end",
                                status="FAILED",
                                output_path=end_out,
                                message=str(exc),
                            )
                        )

        return GateResult(gate_number=self.gate_number, name=self.name, results=results)

