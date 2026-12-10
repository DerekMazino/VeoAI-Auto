"""Contratos base, caché idempotente y modelos de reporte para Compuertas 1 a 5."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Protocol

from pydantic import BaseModel, Field

from veoai_auto.accounts.failover import FlowFailoverExecutor
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.flow.adapter import AspectRatio, VideoMode, VideoResolution


def is_cached(path: Path, force: bool = False) -> bool:
    """Retorna True si el artefacto existe, pesa > 0 bytes y no se indicó --force."""
    if force:
        return False
    return path.exists() and path.is_file() and path.stat().st_size > 0


class PlannedItem(BaseModel):
    item_id: str
    output_path: Path
    cached: bool
    estimated_credits: int = 0
    description: str = ""


class GatePlan(BaseModel):
    gate_number: int
    name: str
    items: List[PlannedItem] = Field(default_factory=list)

    @property
    def pending_count(self) -> int:
        return sum(1 for item in self.items if not item.cached)

    @property
    def cached_count(self) -> int:
        return sum(1 for item in self.items if item.cached)

    @property
    def estimated_credits(self) -> int:
        return sum(item.estimated_credits for item in self.items if not item.cached)


class GateItemResult(BaseModel):
    item_id: str
    status: str  # "GENERATED" | "CACHED" | "FAILED" | "SKIPPED"
    output_path: Optional[Path] = None
    account_id: Optional[str] = None
    message: str = ""


class GateResult(BaseModel):
    gate_number: int
    name: str
    results: List[GateItemResult] = Field(default_factory=list)

    @property
    def generated_count(self) -> int:
        return sum(1 for r in self.results if r.status == "GENERATED")

    @property
    def cached_count(self) -> int:
        return sum(1 for r in self.results if r.status == "CACHED")

    @property
    def failed_count(self) -> int:
        return sum(1 for r in self.results if r.status == "FAILED")


@dataclass
class ExecutionContext:
    """Contexto compartido de ejecución para compuertas."""

    executor: Optional[FlowFailoverExecutor] = None
    video_mode: VideoMode = VideoMode.MIXED
    video_resolution: VideoResolution = VideoResolution.RES_1080P
    force: bool = False
    ref_aspect_ratio: AspectRatio = AspectRatio.LANDSCAPE
    keyframe_aspect_ratio: AspectRatio = AspectRatio.PORTRAIT
    video_aspect_ratio: AspectRatio = AspectRatio.PORTRAIT
    gcp_project: Optional[str] = None
    audio_step: str = "all"
    montage_step: str = "all"
    scenes_filter: Optional[List[str]] = None
    is_long_form: bool = False
    burn_subs: Optional[bool] = None
    whisper_model: str = "small"
    keep_clip_audio: bool = True
    thumbnail_source: str = "keyframes"
    thumbnail_engine: str = "auto"

    def should_run_scene(self, scene_id: str) -> bool:
        """Retorna True si la escena está incluida en `--scene` (o si no hay filtro)."""
        if not self.scenes_filter:
            return True
        normalized = {s.strip().upper() for s in self.scenes_filter if s.strip()}
        return scene_id.strip().upper() in normalized

    def effective_force_for_scene(self, scene_id: str) -> bool:
        """Regenera automáticamente escenas pedidas explícitamente vía `--scene`."""
        return self.force or (bool(self.scenes_filter) and self.should_run_scene(scene_id))


class BaseGate(Protocol):
    gate_number: int
    name: str

    def validate_inputs(self, paths: WorkspacePaths) -> List[str]: ...
    def plan(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GatePlan: ...
    def run(self, paths: WorkspacePaths, ctx: ExecutionContext) -> GateResult: ...

