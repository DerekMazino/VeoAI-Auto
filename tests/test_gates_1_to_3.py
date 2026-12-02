"""Pruebas para Compuertas 1, 2 y 3 (caché, referencias, Start-to-End y failover)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import List

from veoai_auto.accounts.failover import FlowFailoverExecutor
from veoai_auto.accounts.pool import AccountPoolManager
from veoai_auto.accounts.store import AccountPoolStore
from veoai_auto.core.models import AccountRecord
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.flow.adapter import FlowResult, ImageRequest, VideoMode, VideoRequest
from veoai_auto.gates.base import ExecutionContext
from veoai_auto.gates.orchestrator import PipelineOrchestrator


class RecordingSession:
    def __init__(self, acc: AccountRecord, log: List[dict]):
        self.account = acc
        self.log = log

    def sync_credits(self):
        return 50

    def generate_image(self, req: ImageRequest) -> FlowResult:
        req.output_path.parent.mkdir(parents=True, exist_ok=True)
        req.output_path.write_bytes(b"PNG_DATA")
        self.log.append(
            {
                "type": "image",
                "out": req.output_path.name,
                "refs": [p.name for p in req.reference_images],
                "ar": req.aspect_ratio.value,
            }
        )
        return FlowResult(output_path=req.output_path, account_id=self.account.account_id)

    def generate_video(self, req: VideoRequest) -> FlowResult:
        req.output_path.parent.mkdir(parents=True, exist_ok=True)
        req.output_path.write_bytes(b"MP4_DATA")
        self.log.append(
            {
                "type": "video",
                "out": req.output_path.name,
                "mode": req.effective_mode().value,
                "start": req.start_frame.name if req.start_frame else None,
                "end": req.end_frame.name if req.end_frame else None,
            }
        )
        return FlowResult(output_path=req.output_path, account_id=self.account.account_id)

    def close(self):
        pass


class RecordingAdapter:
    def __init__(self, log: List[dict]):
        self.log = log

    def open_session(self, acc: AccountRecord, headless: bool = True):
        return RecordingSession(acc, self.log)

    def interactive_login(self, acc: AccountRecord):
        pass

    def close_all(self):
        pass


def _setup_project(tmp_path: Path) -> WorkspacePaths:
    proj = tmp_path / "ProyectoDemo"
    (proj / "prompts").mkdir(parents=True)
    (proj / "prompts" / "character_sheets.md").write_text(
        "## 1. Hero\n- **ID:** `CHAR_01`\n### Prompt de Generación\n```text\nHero portrait\n```\n",
        encoding="utf-8",
    )
    (proj / "prompts" / "scene_keyframes_9x16.md").write_text(
        """### Escena S_01
- **Modo Flow:** 1 Keyframe
- **Referencias:** CHAR_01
#### Keyframe Inicial Prompt (9:16)
```text
Escena 1 inicio
```
#### Motion Prompt (Veo)
```text
Escena 1 movimiento
```

### Escena S_02
- **Modo Flow:** 2 Keyframes (Start-to-End)
- **Referencias:** CHAR_01
#### Keyframe Inicial Prompt (9:16)
```text
Escena 2 inicio
```
#### Keyframe Final Prompt (9:16)
```text
Escena 2 fin
```
#### Motion Prompt (Veo)
```text
Escena 2 movimiento
```
""",
        encoding="utf-8",
    )
    return WorkspacePaths.resolve(work_dir=proj)


def test_gates_1_to_3_execution_and_cache(tmp_path: Path) -> None:
    paths = _setup_project(tmp_path)
    store = AccountPoolStore(tmp_path / "pool.json")
    mgr = AccountPoolManager(store=store, profiles_dir=tmp_path / "profiles")
    mgr.add_account("acc1", now=datetime(2026, 11, 26, 10, 0, tzinfo=timezone.utc))

    calls: List[dict] = []
    adapter = RecordingAdapter(calls)
    executor = FlowFailoverExecutor(mgr, adapter)
    ctx = ExecutionContext(executor=executor, video_mode=VideoMode.MIXED)
    orch = PipelineOrchestrator()

    results = orch.run(paths, [1, 2, 3], ctx)
    assert [r.generated_count for r in results] == [1, 3, 2]

    # Verificar que Compuerta 2 adjuntó CHAR_01.png y S_02_start.png al end frame
    s02_end_call = next(c for c in calls if c["out"] == "S_02_end.png")
    assert "S_02_start.png" in s02_end_call["refs"]
    assert "CHAR_01.png" in s02_end_call["refs"]

    # Verificar que Compuerta 3 usó fast para S_01 y standard para S_02 en modo mixed
    v_s01 = next(c for c in calls if c["out"] == "S_01.mp4")
    v_s02 = next(c for c in calls if c["out"] == "S_02.mp4")
    assert v_s01["mode"] == "fast"
    assert v_s01["end"] is None
    assert v_s02["mode"] == "standard"
    assert v_s02["end"] == "S_02_end.png"

    # Re-ejecutar sin --force debe usar caché (0 generados)
    calls.clear()
    results_cached = orch.run(paths, [1, 2, 3], ctx)
    assert [r.cached_count for r in results_cached] == [1, 3, 2]
    assert len(calls) == 0


def test_gate2_fails_when_local_ref_missing_and_resolves_from_input_dir(tmp_path: Path) -> None:
    in_dir = tmp_path / "in_proj"
    out_dir = tmp_path / "out_proj"
    (in_dir / "prompts").mkdir(parents=True)
    (in_dir / "prompts" / "scene_keyframes_9x16.md").write_text(
        "### Escena S_01\n- **Personajes vinculados:** CHAR_02\n"
        "- **Keyframe Inicial Prompt (9:16):**\n`Escena con CHAR_02`\n"
        "- **Motion Prompt (Veo):**\n`Movimiento`\n",
        encoding="utf-8",
    )
    paths = WorkspacePaths.resolve(input_dir=in_dir, output_dir=out_dir)

    store = AccountPoolStore(tmp_path / "pool.json")
    mgr = AccountPoolManager(store=store, profiles_dir=tmp_path / "profiles")
    mgr.add_account("acc1", now=datetime(2026, 11, 26, 10, 0, tzinfo=timezone.utc))

    calls: List[dict] = []
    ctx = ExecutionContext(executor=FlowFailoverExecutor(mgr, RecordingAdapter(calls)))
    orch = PipelineOrchestrator()

    # Sin CHAR_02.png en disco, Gate 2 debe fallar esa escena para no romper consistencia
    res_missing = orch.run(paths, [2], ctx)[0]
    assert res_missing.failed_count == 1
    assert len(calls) == 0

    # Al existir CHAR_02.png en input_dir/characters/, Gate 2 lo carga desde disco aunque output_dir sea otro
    (in_dir / "characters").mkdir(parents=True)
    (in_dir / "characters" / "CHAR_02.png").write_bytes(b"PNG_REF")
    res_ok = orch.run(paths, [2], ctx)[0]
    assert res_ok.generated_count == 1
    assert calls[0]["refs"] == ["CHAR_02.png"]


def test_gate1_zero_sheets_and_locations_support(tmp_path: Path) -> None:
    proj = tmp_path / "ProjLoc"
    (proj / "prompts").mkdir(parents=True)
    paths = WorkspacePaths.resolve(work_dir=proj)

    store = AccountPoolStore(tmp_path / "pool.json")
    mgr = AccountPoolManager(store=store, profiles_dir=tmp_path / "profiles")
    mgr.add_account("acc1", now=datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc))

    calls: List[dict] = []
    ctx = ExecutionContext(executor=FlowFailoverExecutor(mgr, RecordingAdapter(calls)))
    orch = PipelineOrchestrator()

    # 0 hojas en Compuerta 1 debe ser válido y terminar sin errores
    res_empty = orch.run(paths, [1], ctx)[0]
    assert res_empty.generated_count == 0
    assert res_empty.failed_count == 0

    # Agregar location_sheets.md (LOC_01) y escena que lo referencia
    (proj / "prompts" / "location_sheets.md").write_text(
        "## 1. Crater\n- **ID:** `LOC_01`\n### Prompt de Generación\n`Volcanic crater`\n",
        encoding="utf-8",
    )
    (proj / "prompts" / "scene_keyframes_9x16.md").write_text(
        "### Escena S_01\n- **Localizaciones vinculadas:** LOC_01\n"
        "- **Keyframe Inicial Prompt (9:16):**\n`Vista del cráter`\n"
        "- **Motion Prompt (Veo):**\n`Paneo lento`\n",
        encoding="utf-8",
    )

    res_g12 = orch.run(paths, [1, 2], ctx)
    assert res_g12[0].generated_count == 1
    assert (paths.locations_dir / "LOC_01.png").exists()
    assert res_g12[1].generated_count == 1
    assert calls[-1]["refs"] == ["LOC_01.png"]


def test_selective_scene_regeneration_gates_2_and_3(tmp_path: Path) -> None:
    paths = _setup_project(tmp_path)
    store = AccountPoolStore(tmp_path / "pool.json")
    mgr = AccountPoolManager(store=store, profiles_dir=tmp_path / "profiles")
    mgr.add_account("acc1", now=datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc))

    calls: List[dict] = []
    orch = PipelineOrchestrator()
    full_ctx = ExecutionContext(executor=FlowFailoverExecutor(mgr, RecordingAdapter(calls)))
    orch.run(paths, [1, 2, 3], full_ctx)

    calls.clear()
    sel_ctx = ExecutionContext(
        executor=FlowFailoverExecutor(mgr, RecordingAdapter(calls)),
        scenes_filter=["S_02"],
    )
    res_g2 = orch.run(paths, [2], sel_ctx)[0]
    assert [r.item_id for r in res_g2.results] == ["S_02_start", "S_02_end"]
    assert res_g2.generated_count == 2

    res_g3 = orch.run(paths, [3], sel_ctx)[0]
    assert [r.item_id for r in res_g3.results] == ["S_02"]
    assert res_g3.generated_count == 1


