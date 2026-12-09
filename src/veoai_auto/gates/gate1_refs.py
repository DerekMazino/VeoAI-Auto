"""Compuerta 1 — Generación de hojas de referencia (personajes, objetos y localizaciones)."""

from __future__ import annotations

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
    group_reference_items,
    parse_agent_prompt_file,
    sheets_to_agent_items,
)
from veoai_auto.parsers.sheets import parse_reference_sheets


class Gate1References:
    gate_number = 1
    name = "Hojas de Referencia"

    def _output_path_for(self, paths: WorkspacePaths, item: AgentPromptItem) -> Path:
        if item.kind == "character":
            return paths.characters_dir / f"{item.name}.png"
        if item.kind == "location":
            return paths.locations_dir / f"{item.name}.png"
        return paths.props_dir / f"{item.name}.png"

    def _collect_items(self, paths: WorkspacePaths) -> List[Tuple[AgentPromptItem, Path]]:
        if paths.referencias_txt is not None and paths.referencias_txt.exists():
            _, raw_items = parse_agent_prompt_file(
                paths.referencias_txt, default_kind="reference"
            )
            ordered: List[AgentPromptItem] = []
            for _, group in group_reference_items(raw_items):
                ordered.extend(group)
            return [(it, self._output_path_for(paths, it)) for it in ordered]

        chars = parse_reference_sheets(paths.character_sheets, kind="character")
        props = parse_reference_sheets(paths.object_sheets, kind="object")
        locs = parse_reference_sheets(paths.location_sheets, kind="location")
        agent_items = sheets_to_agent_items(chars + props + locs)
        return [(it, self._output_path_for(paths, it)) for it in agent_items]

    def validate_inputs(self, paths: WorkspacePaths) -> List[str]:
        return paths.validate_gate_inputs([1])

    def plan(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GatePlan:
        planned: List[PlannedItem] = []
        for item, out_path in self._collect_items(paths):
            planned.append(
                PlannedItem(
                    item_id=item.name,
                    output_path=out_path,
                    cached=is_cached(out_path, force=ctx.force),
                    estimated_credits=0,
                    description=f"Hoja {item.kind} ({ctx.ref_aspect_ratio.value})",
                )
            )
        return GatePlan(gate_number=self.gate_number, name=self.name, items=planned)

    def run(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GateResult:
        if ctx.executor is None:
            raise RuntimeError("Se requiere FlowFailoverExecutor para ejecutar Compuerta 1.")

        paths.ensure_output_dirs()
        results: List[GateItemResult] = []
        pending_items: List[AgentPromptItem] = []
        out_map: Dict[str, Path] = {}

        for item, out_path in self._collect_items(paths):
            out_map[item.name] = out_path
            if is_cached(out_path, force=ctx.force):
                results.append(
                    GateItemResult(
                        item_id=item.name,
                        status="CACHED",
                        output_path=out_path,
                    )
                )
            else:
                pending_items.append(item)

        if not pending_items:
            return GateResult(gate_number=self.gate_number, name=self.name, results=results)

        category_labels = {
            "character": "character sheet",
            "object": "object sheet",
            "location": "location sheet",
            "other": "visual",
        }

        first_batch = True
        for kind, group in group_reference_items(pending_items):
            for chunk in chunk_agent_items(group):
                batch_prompt = build_agent_batch_prompt(
                    chunk,
                    media_kind="image",
                    aspect_ratio=ctx.ref_aspect_ratio.value,
                    model_name="Nano Banana 3",
                    category_label=category_labels.get(kind, "visual"),
                )
                expected_outputs = {it.name: out_map[it.name] for it in chunk}
                batch_req = AgentBatchRequest(
                    prompt=batch_prompt,
                    expected_outputs=expected_outputs,
                    media_kind="image",
                    aspect_ratio=ctx.ref_aspect_ratio,
                    model_name="Nano Banana 3",
                    flow_project_name=paths.project_name,
                    create_new_project=first_batch,
                )
                first_batch = False

                def _op(session, _acc, _chunk=chunk, _req=batch_req):
                    if hasattr(session, "run_agent_batch"):
                        return session.run_agent_batch(_req)
                    saved: Dict[str, Path] = {}
                    failed: Dict[str, str] = {}
                    for it in _chunk:
                        img_req = ImageRequest(
                            prompt=it.prompt,
                            output_path=out_map[it.name],
                            aspect_ratio=ctx.ref_aspect_ratio,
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
                    f"[Compuerta 1] Agente de Flow ({kind}): generando {len(chunk)} referencia(s)...",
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
                        if it.name in batch_res.saved:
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
                                    output_path=out_map[it.name],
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
                                output_path=out_map[it.name],
                                message=str(exc),
                            )
                        )

        return GateResult(gate_number=self.gate_number, name=self.name, results=results)
