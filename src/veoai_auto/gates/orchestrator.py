"""Orquestador de ejecución por compuertas (1 a 5) y planificación dry-run."""

from __future__ import annotations

from typing import Dict, List, Optional

from veoai_auto.core.errors import ValidationError
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.gates.base import BaseGate, ExecutionContext, GatePlan, GateResult
from veoai_auto.gates.gate1_refs import Gate1References
from veoai_auto.gates.gate2_keyframes import Gate2Keyframes
from veoai_auto.gates.gate3_video import Gate3Video
from veoai_auto.gates.gate4_audio import Gate4Audio
from veoai_auto.gates.gate5_montage import Gate5Montage


def resolve_gate_range(
    gate: Optional[str] = None,
    from_gate: Optional[int] = None,
    to_gate: Optional[int] = None,
    available_gates: Optional[List[int]] = None,
) -> List[int]:
    """Resuelve una lista ordenada de compuertas a partir de --gate o --from-gate/--to-gate."""
    valid = available_gates or [1, 2, 3, 4, 5]
    max_g = max(valid)

    if from_gate is not None or to_gate is not None:
        start = from_gate if from_gate is not None else min(valid)
        end = to_gate if to_gate is not None else max_g
        if start < 1 or end > max_g or start > end:
            raise ValidationError(f"Rango de compuertas inválido: {start}..{end}")
        return [g for g in range(start, end + 1) if g in valid]

    if not gate or gate.strip().lower() == "all":
        return list(valid)

    selected: List[int] = []
    for part in gate.split(","):
        try:
            num = int(part.strip())
        except ValueError as exc:
            raise ValidationError(f"Identificador de compuerta inválido: '{part}'") from exc
        if num not in valid:
            raise ValidationError(f"Compuerta {num} fuera de rango (disponibles: {valid}).")
        if num not in selected:
            selected.append(num)
    return sorted(selected)


class PipelineOrchestrator:
    """Coordina validación, plan (--dry-run) y ejecución de compuertas."""

    def __init__(self, gates: Optional[Dict[int, BaseGate]] = None) -> None:
        self._gates: Dict[int, BaseGate] = gates or {
            1: Gate1References(),
            2: Gate2Keyframes(),
            3: Gate3Video(),
            4: Gate4Audio(),
            5: Gate5Montage(),
        }

    def available_numbers(self) -> List[int]:
        return sorted(self._gates.keys())

    def validate(self, paths: WorkspacePaths, gate_numbers: List[int]) -> None:
        errors: List[str] = []
        missing = [num for num in gate_numbers if num not in self._gates]
        for num in missing:
            errors.append(f"Compuerta {num} aún no implementada.")
        errors.extend(paths.validate_gate_inputs([n for n in gate_numbers if n in self._gates]))
        if errors:
            raise ValidationError("\n".join(errors))

    def plan(
        self, paths: WorkspacePaths, gate_numbers: List[int], ctx: ExecutionContext
    ) -> List[GatePlan]:
        self.validate(paths, gate_numbers)
        return [self._gates[num].plan(paths, ctx) for num in gate_numbers]

    def run(
        self, paths: WorkspacePaths, gate_numbers: List[int], ctx: ExecutionContext
    ) -> List[GateResult]:
        self.validate(paths, gate_numbers)
        return [self._gates[num].run(paths, ctx) for num in gate_numbers]

