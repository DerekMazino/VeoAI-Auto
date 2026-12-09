"""Compuerta 2 — Generación de keyframes iniciales y finales vía Agente de Flow."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Dict, List, Tuple

from veoai_auto.core.errors import FlowExecutionError
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.flow.adapter import AgentBatchRequest, AgentBatchResult, ImageRequest
from veoai_auto.gates.base import (
    ExecutionContext,
    GateItemResult,
    GatePlan,
    GateResult,
    PlannedItem,
    is_cached,
)
from veoai_auto.parsers.flow_agent import (
    AgentPromptItem,
    build_agent_batch_prompt,
    chunk_agent_items,
    keyframes_to_agent_items,
    parse_agent_prompt_file,
)
from veoai_auto.parsers.keyframes import parse_scene_keyframes


class Gate2Keyframes:
    gate_number = 2
    name = "Keyframes de Escena"

    def _collect_items(self, paths: WorkspacePaths) -> List[AgentPromptItem]:
        if paths.keyframes_txt is not None and paths.keyframes_txt.exists():
            _, items = parse_agent_prompt_file(
                paths.keyframes_txt, default_kind="keyframe"
            )
            return items
        scenes = parse_scene_keyframes(paths.scene_keyframes)
        return keyframes_to_agent_items(scenes)

    def _resolve_item_refs(
        self, paths: WorkspacePaths, item: AgentPromptItem
    ) -> Tuple[List[Path], List[str]]:
        resolved: List[Path] = []
        missing: List[str] = []
        for mention in item.mentions:
            # Referencias de hojas (CHAR_*, PROP_*, OBJ_*, LOC_*) deben existir en disco
            if mention.upper().startswith(("CHAR_", "PROP_", "OBJ_", "LOC_")):
                found = paths.resolve_local_reference(mention)
                if found is not None:
                    resolved.append(found)
                else:
                    missing.append(mention)
            else:
                found = paths.resolve_local_asset(mention)
                if found is not None:
                    resolved.append(found)
        return resolved, missing

    def validate_inputs(self, paths: WorkspacePaths) -> List[str]:
        return paths.validate_gate_inputs([2])

    def plan(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GatePlan:
        planned: List[PlannedItem] = []
        for item in self._collect_items(paths):
            scene_id = item.scene_id or item.name
            if not ctx.should_run_scene(scene_id):
                continue
            force_scene = ctx.effective_force_for_scene(scene_id)
            out_path = paths.keyframes_dir / f"{item.name}.png"
            kind_label = "final" if item.name.endswith("_end") else "inicial"
            planned.append(
                PlannedItem(
                    item_id=item.name,
                    output_path=out_path,
                    cached=is_cached(out_path, force=force_scene),
                    estimated_credits=0,
                    description=f"Keyframe {kind_label} ({ctx.keyframe_aspect_ratio.value})",
                )
            )
        return GatePlan(gate_number=self.gate_number, name=self.name, items=planned)

    def _sync_fallback_copy(
        self, paths: WorkspacePaths, item: AgentPromptItem, out_path: Path, force: bool
    ) -> None:
        if item.name.endswith("_start") and item.scene_id and out_path.exists():
            fallback_copy = paths.video_dir / f"{item.scene_id}.png"
            if not fallback_copy.exists() or force:
                shutil.copy2(out_path, fallback_copy)

    def run(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GateResult:
        if ctx.executor is None:
            raise RuntimeError("Se requiere FlowFailoverExecutor para ejecutar Compuerta 2.")

        paths.ensure_output_dirs()
        results: List[GateItemResult] = []
        pending: List[Tuple[AgentPromptItem, Path, List[Path], bool]] = []

        for item in self._collect_items(paths):
            scene_id = item.scene_id or item.name
            if not ctx.should_run_scene(scene_id):
                continue
            force_scene = ctx.effective_force_for_scene(scene_id)
            out_path = paths.keyframes_dir / f"{item.name}.png"

            if is_cached(out_path, force=force_scene):
                self._sync_fallback_copy(paths, item, out_path, force=force_scene)
                results.append(
                    GateItemResult(
                        item_id=item.name,
                        status="CACHED",
                        output_path=out_path,
                    )
                )
                continue

            refs, missing_refs = self._resolve_item_refs(paths, item)
            if missing_refs:
                results.append(
                    GateItemResult(
                        item_id=item.name,
                        status="FAILED",
                        output_path=out_path,
                        message=(
                            f"Faltan imágenes de referencia locales en disco: {missing_refs}. "
                            "Ejecuta la Compuerta 1 primero para mantener consistencia."
                        ),
                    )
                )
                continue

            pending.append((item, out_path, refs, force_scene))

        if not pending:
            return GateResult(gate_number=self.gate_number, name=self.name, results=results)

        pending_items = [entry[0] for entry in pending]
        entry_map = {entry[0].name: entry for entry in pending}

        for chunk in chunk_agent_items(pending_items):
            batch_prompt = build_agent_batch_prompt(
                chunk,
                media_kind="image",
                aspect_ratio=ctx.keyframe_aspect_ratio.value,
                model_name="Nano Banana 3",
            )
            expected_outputs = {it.name: entry_map[it.name][1] for it in chunk}
            upload_assets: List[Path] = []
            seen_uploads: set[Path] = set()
            for it in chunk:
                for ref_path in entry_map[it.name][2]:
                    if ref_path not in seen_uploads:
                        seen_uploads.add(ref_path)
                        upload_assets.append(ref_path)

            batch_req = AgentBatchRequest(
                prompt=batch_prompt,
                expected_outputs=expected_outputs,
                media_kind="image",
                aspect_ratio=ctx.keyframe_aspect_ratio,
                model_name="Nano Banana 3",
                upload_assets=upload_assets,
                flow_project_name=paths.project_name,
                create_new_project=False,
            )

            def _op(session, _acc, _chunk=chunk, _req=batch_req):
                if hasattr(session, "run_agent_batch"):
                    return session.run_agent_batch(_req)
                saved: Dict[str, Path] = {}
                failed: Dict[str, str] = {}
                for it in _chunk:
                    _, out_p, ref_list, _ = entry_map[it.name]
                    extra_refs = list(ref_list)
                    if it.name.endswith("_end") and it.scene_id:
                        start_cand = paths.keyframes_dir / f"{it.scene_id}_start.png"
                        if start_cand.exists() and start_cand not in extra_refs:
                            extra_refs = [start_cand] + extra_refs
                    img_req = ImageRequest(
                        prompt=it.prompt,
                        output_path=out_p,
                        aspect_ratio=ctx.keyframe_aspect_ratio,
                        reference_images=extra_refs,
                        variations=1,
                        flow_project_name=paths.project_name,
                    )
                    try:
                        r = session.generate_image(img_req)
                        saved[it.name] = r.output_path
                    except FlowExecutionError as exc:
                        failed[it.name] = str(exc)
                return AgentBatchResult(
                    saved=saved, failed=failed, account_id=_acc.account_id
                )

            print(
                f"[Compuerta 2] Agente de Flow: generando lote de {len(chunk)} keyframe(s)...",
                file=sys.stderr,
                flush=True,
            )
            try:
                batch_res: AgentBatchResult = ctx.executor.execute(
                    _op,
                    estimated_credits=0,
                    operation_name="image",
                    model_name="Nano Banana 3",
                    project_name=paths.project_name,
                )
                for it in chunk:
                    _, out_p, _, force_s = entry_map[it.name]
                    if it.name in batch_res.saved:
                        self._sync_fallback_copy(paths, it, batch_res.saved[it.name], force=force_s)
                        results.append(
                            GateItemResult(
                                item_id=it.name,
                                status="GENERATED",
                                output_path=batch_res.saved[it.name],
                                account_id=batch_res.account_id,
                            )
                        )
                    else:
                        results.append(
                            GateItemResult(
                                item_id=it.name,
                                status="FAILED",
                                output_path=out_p,
                                account_id=batch_res.account_id,
                                message=batch_res.failed.get(
                                    it.name,
                                    f"No descargado desde cuenta '{batch_res.account_id}' "
                                    f"(proyecto '{paths.project_name}').",
                                ),
                            )
                        )
            except FlowExecutionError as exc:
                for it in chunk:
                    results.append(
                        GateItemResult(
                            item_id=it.name,
                            status="FAILED",
                            output_path=entry_map[it.name][1],
                            message=str(exc),
                        )
                    )

        return GateResult(gate_number=self.gate_number, name=self.name, results=results)
