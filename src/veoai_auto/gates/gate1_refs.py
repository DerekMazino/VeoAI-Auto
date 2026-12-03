"""Compuerta 1 — Generación de hojas de referencia (personajes y objetos)."""

from __future__ import annotations

from pathlib import Path
from typing import List, Tuple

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
from veoai_auto.parsers.sheets import ReferenceSheet, parse_reference_sheets


class Gate1References:
    gate_number = 1
    name = "Hojas de Referencia"

    def _collect_sheets(self, paths: WorkspacePaths) -> List[Tuple[ReferenceSheet, Path]]:
        chars = parse_reference_sheets(paths.character_sheets, kind="character")
        props = parse_reference_sheets(paths.object_sheets, kind="prop")
        locs = parse_reference_sheets(paths.location_sheets, kind="location")
        items: List[Tuple[ReferenceSheet, Path]] = []
        for sheet in chars:
            items.append((sheet, paths.characters_dir / f"{sheet.sheet_id}.png"))
        for sheet in props:
            items.append((sheet, paths.props_dir / f"{sheet.sheet_id}.png"))
        for sheet in locs:
            items.append((sheet, paths.locations_dir / f"{sheet.sheet_id}.png"))
        return items

    def validate_inputs(self, paths: WorkspacePaths) -> List[str]:
        return paths.validate_gate_inputs([1])

    def plan(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GatePlan:
        planned: List[PlannedItem] = []
        for sheet, out_path in self._collect_sheets(paths):
            planned.append(
                PlannedItem(
                    item_id=sheet.sheet_id,
                    output_path=out_path,
                    cached=is_cached(out_path, force=ctx.force),
                    estimated_credits=0,
                    description=f"Hoja {sheet.kind} ({ctx.ref_aspect_ratio.value})",
                )
            )
        return GatePlan(gate_number=self.gate_number, name=self.name, items=planned)

    def run(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GateResult:
        if ctx.executor is None:
            raise RuntimeError("Se requiere FlowFailoverExecutor para ejecutar Compuerta 1.")

        paths.ensure_output_dirs()
        results: List[GateItemResult] = []

        for sheet, out_path in self._collect_sheets(paths):
            if is_cached(out_path, force=ctx.force):
                results.append(
                    GateItemResult(
                        item_id=sheet.sheet_id,
                        status="CACHED",
                        output_path=out_path,
                    )
                )
                continue

            req = ImageRequest(
                prompt=sheet.prompt,
                output_path=out_path,
                aspect_ratio=ctx.ref_aspect_ratio,
                variations=1,
                flow_project_name=f"{paths.project_name} - C1 Hojas",
            )
            try:
                res = ctx.executor.execute(
                    lambda session, _acc, r=req: session.generate_image(r),
                    estimated_credits=0,
                    operation_name="image",
                    model_name="Nano Banana 2.1",
                    project_name=paths.project_name,
                    is_regeneration=out_path.exists(),
                )
                results.append(
                    GateItemResult(
                        item_id=sheet.sheet_id,
                        status="GENERATED",
                        output_path=res.output_path,
                        account_id=res.account_id,
                    )
                )
            except FlowExecutionError as exc:
                results.append(
                    GateItemResult(
                        item_id=sheet.sheet_id,
                        status="FAILED",
                        output_path=out_path,
                        message=str(exc),
                    )
                )

        return GateResult(gate_number=self.gate_number, name=self.name, results=results)

