"""Compuerta 3 — Animación de escenas en Google Flow (Agente de Flow + Veo 3.1 - Lite)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from veoai_auto.core.errors import FlowExecutionError
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.flow.adapter import AgentBatchRequest, AgentBatchResult, VideoRequest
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
    animations_to_agent_items,
    build_agent_batch_prompt,
    parse_agent_prompt_file,
)
from veoai_auto.parsers.keyframes import parse_scene_keyframes

VEO_LITE_MODEL = "Veo 3.1 - Lite"


class Gate3Video:
    gate_number = 3
    name = "Animación de Video"

    def _collect_items(self, paths: WorkspacePaths) -> List[AgentPromptItem]:
        if paths.animaciones_txt is not None and paths.animaciones_txt.exists():
            _, items = parse_agent_prompt_file(
                paths.animaciones_txt, default_kind="video"
            )
            return items
        scenes = parse_scene_keyframes(paths.scene_keyframes)
        return animations_to_agent_items(scenes)

    def _find_start_frame(self, paths: WorkspacePaths, scene_id: str) -> Optional[Path]:
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            candidates = (
                paths.keyframes_dir / f"{scene_id}_start{ext}",
                paths.video_dir / f"{scene_id}{ext}",
                paths.input_root / "video" / "keyframes" / f"{scene_id}_start{ext}",
                paths.input_root / "video" / f"{scene_id}{ext}",
            )
            for cand in candidates:
                if cand.exists() and cand.stat().st_size > 0:
                    return cand.resolve()
        return None

    def _resolve_keyframes_for_item(
        self, paths: WorkspacePaths, item: AgentPromptItem, scene_id: str
    ) -> Tuple[List[Path], Optional[Path], Optional[Path]]:
        """Resuelve los keyframes locales requeridos por una animación (`@S_XX_start`, `@S_XX_end`)."""
        uploads: List[Path] = []
        seen: set[Path] = set()
        start_frame: Optional[Path] = None
        end_frame: Optional[Path] = None

        for mention in item.mentions:
            found = paths.resolve_local_asset(mention)
            if found is None and mention.endswith("_start"):
                found = self._find_start_frame(paths, scene_id)
            if found is not None and found not in seen:
                seen.add(found)
                uploads.append(found)
                if mention.endswith("_end"):
                    end_frame = found
                elif start_frame is None:
                    start_frame = found

        if start_frame is None:
            fallback_start = self._find_start_frame(paths, scene_id)
            if fallback_start is not None:
                start_frame = fallback_start
                if fallback_start not in seen:
                    uploads.append(fallback_start)

        return uploads, start_frame, end_frame

    def validate_inputs(self, paths: WorkspacePaths) -> List[str]:
        return paths.validate_gate_inputs([3])

    def plan(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GatePlan:
        planned: List[PlannedItem] = []
        for item in self._collect_items(paths):
            scene_id = item.scene_id or item.name
            if not ctx.should_run_scene(scene_id):
                continue
            out_mp4 = paths.video_dir / f"{scene_id}.mp4"
            planned.append(
                PlannedItem(
                    item_id=scene_id,
                    output_path=out_mp4,
                    cached=is_cached(out_mp4, force=ctx.effective_force_for_scene(scene_id)),
                    estimated_credits=10,
                    description=f"Video {VEO_LITE_MODEL} ({ctx.video_aspect_ratio.value})",
                )
            )
        return GatePlan(gate_number=self.gate_number, name=self.name, items=planned)

    def run(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GateResult:
        if ctx.executor is None:
            raise RuntimeError("Se requiere FlowFailoverExecutor para ejecutar Compuerta 3.")

        paths.ensure_output_dirs()
        results: List[GateItemResult] = []
        pending: List[Tuple[AgentPromptItem, str, Path, List[Path], Path, Optional[Path]]] = []

        for item in self._collect_items(paths):
            scene_id = item.scene_id or item.name
            if not ctx.should_run_scene(scene_id):
                continue

            out_mp4 = paths.video_dir / f"{scene_id}.mp4"
            if is_cached(out_mp4, force=ctx.effective_force_for_scene(scene_id)):
                results.append(
                    GateItemResult(
                        item_id=scene_id,
                        status="CACHED",
                        output_path=out_mp4,
                    )
                )
                continue

            uploads, start_frame, end_frame = self._resolve_keyframes_for_item(
                paths, item, scene_id
            )
            if start_frame is None:
                results.append(
                    GateItemResult(
                        item_id=scene_id,
                        status="FAILED",
                        output_path=out_mp4,
                        message="Falta keyframe inicial; montaje usará fallback si aplica.",
                    )
                )
                continue

            pending.append((item, scene_id, out_mp4, uploads, start_frame, end_frame))

        if not pending:
            return GateResult(gate_number=self.gate_number, name=self.name, results=results)

        pending_items = [entry[0] for entry in pending]
        entry_map = {entry[0].name: entry for entry in pending}
        completed_all: Dict[str, Tuple[Path, str]] = {}
        failed_all: Dict[str, Tuple[str, str]] = {}
        initial_mtimes: Dict[str, Optional[float]] = {
            it.name: (
                entry_map[it.name][2].stat().st_mtime
                if entry_map[it.name][2].exists()
                else None
            )
            for it in pending_items
        }
        last_account_id: List[str] = [""]

        def _sync_fresh_on_disk() -> None:
            for it in pending_items:
                if it.name in completed_all:
                    continue
                out_p = entry_map[it.name][2]
                if out_p.exists() and out_p.stat().st_size > 0:
                    prev_mt = initial_mtimes[it.name]
                    if prev_mt is None or out_p.stat().st_mtime > prev_mt:
                        completed_all[it.name] = (out_p, last_account_id[0])

        while True:
            _sync_fresh_on_disk()
            remaining_all = [
                it
                for it in pending_items
                if it.name not in completed_all and it.name not in failed_all
            ]
            if not remaining_all:
                break

            def _op(session, _acc):
                _sync_fresh_on_disk()
                last_account_id[0] = _acc.account_id
                remaining = [
                    it
                    for it in pending_items
                    if it.name not in completed_all and it.name not in failed_all
                ]
                if not remaining:
                    return AgentBatchResult(
                        saved={},
                        failed={},
                        account_id=_acc.account_id,
                        credits_spent=0,
                    )

                live_bal = session.sync_credits()
                effective_credits = (
                    live_bal if live_bal is not None else _acc.credits_remaining
                )
                max_for_account = min(24, max(1, effective_credits // 10))
                sub_batch = remaining[:max_for_account]

                if hasattr(session, "run_agent_batch"):
                    upload_assets: List[Path] = []
                    seen_u: set[Path] = set()
                    for it in sub_batch:
                        for kf_path in entry_map[it.name][3]:
                            if kf_path not in seen_u:
                                seen_u.add(kf_path)
                                upload_assets.append(kf_path)

                    batch_prompt = build_agent_batch_prompt(
                        sub_batch,
                        media_kind="video",
                        aspect_ratio=ctx.video_aspect_ratio.value,
                        model_name=VEO_LITE_MODEL,
                    )
                    batch_req = AgentBatchRequest(
                        prompt=batch_prompt,
                        expected_outputs={it.name: entry_map[it.name][2] for it in sub_batch},
                        media_kind="video",
                        aspect_ratio=ctx.video_aspect_ratio,
                        model_name=VEO_LITE_MODEL,
                        upload_assets=upload_assets,
                        flow_project_name=paths.project_name,
                        replace_existing_assets=bool(ctx.force or ctx.scenes_filter),
                        video_resolution=ctx.video_resolution,
                    )
                    res = session.run_agent_batch(batch_req)
                    for name, saved_path in res.saved.items():
                        completed_all[name] = (saved_path, res.account_id)
                    for name, err_msg in res.failed.items():
                        if name not in completed_all:
                            failed_all[name] = (err_msg, res.account_id)
                    if res.credits_spent is None:
                        res.credits_spent = len(res.saved) * 10
                    return res

                # Respaldo para adaptadores/mocks sin `run_agent_batch`
                saved: Dict[str, Path] = {}
                failed: Dict[str, str] = {}
                for it in sub_batch:
                    _, s_id, out_mp4, _, s_frame, e_frame = entry_map[it.name]
                    vreq = VideoRequest(
                        prompt=it.prompt,
                        output_path=out_mp4,
                        aspect_ratio=ctx.video_aspect_ratio,
                        video_mode=ctx.video_mode,
                        model_name=VEO_LITE_MODEL,
                        resolution=ctx.video_resolution,
                        start_frame=s_frame,
                        end_frame=e_frame,
                        variations=1,
                        flow_project_name=paths.project_name,
                        collection_name=s_id,
                    )
                    try:
                        vres = session.generate_video(vreq)
                        saved[it.name] = vres.output_path
                        completed_all[it.name] = (vres.output_path, vres.account_id)
                    except FlowExecutionError as exc:
                        failed[it.name] = str(exc)
                        failed_all[it.name] = (str(exc), _acc.account_id)
                return AgentBatchResult(
                    saved=saved,
                    failed=failed,
                    account_id=_acc.account_id,
                    credits_spent=len(saved) * 10,
                )

            print(
                f"[Compuerta 3] Agente de Flow ({VEO_LITE_MODEL}): animando lote ({len(remaining_all)} pendiente(s))...",
                file=sys.stderr,
                flush=True,
            )
            try:
                ctx.executor.execute(
                    _op,
                    estimated_credits=10,
                    operation_name="video",
                    model_name=VEO_LITE_MODEL,
                    project_name=paths.project_name,
                )
            except FlowExecutionError as exc:
                _sync_fresh_on_disk()
                for it in pending_items:
                    if it.name not in completed_all and it.name not in failed_all:
                        failed_all[it.name] = (str(exc), last_account_id[0])
                break

        for it in pending_items:
            _, s_id, out_mp4, _, _, _ = entry_map[it.name]
            if it.name in completed_all:
                saved_p, acc_id = completed_all[it.name]
                results.append(
                    GateItemResult(
                        item_id=s_id,
                        status="GENERATED",
                        output_path=saved_p,
                        account_id=acc_id,
                    )
                )
            else:
                err_msg, acc_id = failed_all.get(
                    it.name, ("no descargado", last_account_id[0])
                )
                acc_note = f" | cuenta: '{acc_id}', proyecto: '{paths.project_name}'" if acc_id else ""
                results.append(
                    GateItemResult(
                        item_id=s_id,
                        status="FAILED",
                        output_path=out_mp4,
                        account_id=acc_id or None,
                        message=(
                            f"Falló en Flow ({err_msg}{acc_note}); "
                            "el montaje usará Ken Burns 2.5D como fallback."
                        ),
                    )
                )

        return GateResult(gate_number=self.gate_number, name=self.name, results=results)
