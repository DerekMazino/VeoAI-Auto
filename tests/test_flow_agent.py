"""Pruebas del modo Agente de Flow (parsers .txt, traducción .md, lotes <=24 y failover parcial)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import List

from veoai_auto.accounts.failover import FlowFailoverExecutor
from veoai_auto.accounts.pool import AccountPoolManager
from veoai_auto.accounts.store import AccountPoolStore
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.flow.adapter import (
    AgentBatchRequest,
    AgentBatchResult,
    FlowQuotaExhaustedError,
)
from veoai_auto.gates.base import ExecutionContext
from veoai_auto.gates.gate1_refs import Gate1References
from veoai_auto.gates.gate2_keyframes import Gate2Keyframes
from veoai_auto.gates.gate3_video import Gate3Video
from veoai_auto.parsers.flow_agent import (
    animations_to_agent_items,
    chunk_agent_items,
    group_reference_items,
    keyframes_to_agent_items,
    parse_agent_prompt_file,
)
from veoai_auto.parsers.keyframes import parse_scene_keyframes


def test_parse_txt_files_ordering_and_chunking(tmp_path: Path) -> None:
    refs_txt = tmp_path / "Referencias_SH-080.txt"
    refs_txt.write_text(
        "PROMPT FOR FLOW AGENT:\nGenerate refs\n\n"
        "1. LOC_01:\nDark lab hall\n\n"
        "2. PROP_01:\nLaser bench\n\n"
        "3. CHAR_02:\nPhysicist portrait\n",
        encoding="utf-8",
    )
    _, ref_items = parse_agent_prompt_file(refs_txt, default_kind="reference")
    grouped = group_reference_items(ref_items)
    assert [k for k, _ in grouped] == ["character", "object", "location"]
    assert grouped[0][1][0].name == "CHAR_02"
    assert grouped[1][1][0].name == "PROP_01"
    assert grouped[2][1][0].name == "LOC_01"

    # Chunking > 24 items splits into blocks of max 24
    many_txt = tmp_path / "Lista_Prompts_Keyframes_LONG.txt"
    many_txt.write_text(
        "\n".join(f"{i}. L_{i:02d}_start:\nUse @CHAR_02. Scene {i}" for i in range(1, 31)),
        encoding="utf-8",
    )
    _, kf_items = parse_agent_prompt_file(many_txt, default_kind="keyframe")
    assert len(kf_items) == 30
    chunks = chunk_agent_items(kf_items)
    assert [len(c) for c in chunks] == [24, 6]
    assert kf_items[0].mentions == ["CHAR_02"]


def test_md_translation_to_agent_items(tmp_path: Path) -> None:
    md = tmp_path / "scene_keyframes_9x16.md"
    md.write_text(
        "### Escena S_01\n"
        "- **Modo Flow:** 1 Keyframe\n"
        "- **Referencias:** `CHAR_02`, `PROP_01`\n"
        "#### Keyframe Inicial Prompt (9:16)\n`Dark lab`\n"
        "#### Motion Prompt (Veo)\n`Slow push in`\n\n"
        "### Escena S_02\n"
        "- **Modo Flow:** 2 Keyframes (Start-to-End)\n"
        "- **Referencias:** `PROP_01`\n"
        "#### Keyframe Inicial Prompt (9:16)\n`Start frame`\n"
        "#### Keyframe Final Prompt (9:16)\n`End frame`\n"
        "#### Motion Prompt (Veo)\n`Beam surges`\n",
        encoding="utf-8",
    )
    scenes = parse_scene_keyframes(md)
    kf_items = keyframes_to_agent_items(scenes)
    assert [i.name for i in kf_items] == ["S_01_start", "S_02_start", "S_02_end"]
    assert kf_items[0].mentions == ["CHAR_02", "PROP_01"]

    anim_items = animations_to_agent_items(scenes)
    assert [i.name for i in anim_items] == ["S_01_start_video", "S_02_end_video"]
    assert "@S_01_start" in anim_items[0].prompt
    assert "@S_02_start" in anim_items[1].prompt and "@S_02_end" in anim_items[1].prompt


def test_gates_1_to_3_flow_agent_and_partial_failover(tmp_path: Path) -> None:
    proj = tmp_path / "SH-080"
    prompts = proj / "prompts"
    prompts.mkdir(parents=True)

    (prompts / "Referencias_SH-080.txt").write_text(
        "1. PROP_01:\nOptical bench\n\n2. CHAR_02:\nPhysicist\n\n3. LOC_01:\nHarvard lab\n",
        encoding="utf-8",
    )
    (prompts / "Lista_Prompts_Keyframes_SH-080.txt").write_text(
        "1. S_01_start:\nUse @CHAR_02 and @PROP_01. Scene 1\n\n"
        "2. S_02_start:\nUse @LOC_01. Scene 2 start\n\n"
        "3. S_02_end:\nUse @LOC_01. Scene 2 end\n",
        encoding="utf-8",
    )
    (prompts / "Lista_Prompts_Animaciones_SH-080.txt").write_text(
        "1. S_01_start_video:\nAnimate @S_01_start: push in\n\n"
        "2. S_02_end_video:\nAnimate from @S_02_start to @S_02_end: beam surge\n",
        encoding="utf-8",
    )

    paths = WorkspacePaths.resolve(work_dir=proj)
    assert paths.referencias_txt == prompts / "Referencias_SH-080.txt"
    assert paths.keyframes_txt == prompts / "Lista_Prompts_Keyframes_SH-080.txt"
    assert paths.animaciones_txt == prompts / "Lista_Prompts_Animaciones_SH-080.txt"
    assert paths.validate_gate_inputs([1, 2, 3]) == []

    now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    mgr = AccountPoolManager(
        store=AccountPoolStore(tmp_path / "pool.json"),
        profiles_dir=tmp_path / "profiles",
    )
    mgr.add_account("acc1", priority=1, now=now)
    mgr.add_account("acc2", priority=2, now=now)

    recorded_batches: List[tuple[str, AgentBatchRequest]] = []

    class FakeAgentSession:
        def __init__(self, acc):
            self.account = acc

        def sync_credits(self):
            return self.account.credits_remaining

        def run_agent_batch(self, req: AgentBatchRequest) -> AgentBatchResult:
            recorded_batches.append((self.account.account_id, req))
            # Simular agotamiento de créditos en Compuerta 3 tras completar S_01 en acc1
            if req.media_kind == "video" and self.account.account_id == "acc1":
                first_name = "S_01_start_video"
                out_first = req.expected_outputs[first_name]
                out_first.parent.mkdir(parents=True, exist_ok=True)
                out_first.write_bytes(b"MP4_S01")
                raise FlowQuotaExhaustedError("Sin créditos en acc1")

            saved = {}
            for name, out_p in req.expected_outputs.items():
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_bytes(f"DATA_{name}".encode("utf-8"))
                saved[name] = out_p
            return AgentBatchResult(saved=saved, failed={}, account_id=self.account.account_id)

        def close(self):
            pass

    class FakeAgentAdapter:
        def open_session(self, acc, headless: bool = True):
            return FakeAgentSession(acc)

        def interactive_login(self, acc, target_url=None):
            pass

        def close_all(self):
            pass

    executor = FlowFailoverExecutor(mgr, FakeAgentAdapter())
    ctx = ExecutionContext(executor=executor)

    r1 = Gate1References().run(paths, ctx)
    assert r1.generated_count == 3
    # Compuerta 1 envía en orden estricto: CHAR -> PROP -> LOC, todo en 1 proyecto ("SH-080")
    assert [list(req.expected_outputs.keys()) for _, req in recorded_batches[:3]] == [
        ["CHAR_02"],
        ["PROP_01"],
        ["LOC_01"],
    ]
    assert all(req.flow_project_name == "SH-080" for _, req in recorded_batches[:3])
    assert all(req.create_new_project is False for _, req in recorded_batches[:3])
    assert all(req.model_name == "Nano Banana 3" for _, req in recorded_batches[:3])
    assert all(acc == "acc1" for acc, _ in recorded_batches[:3])

    r2 = Gate2Keyframes().run(paths, ctx)
    assert r2.generated_count == 3
    assert (paths.video_dir / "S_01.png").exists()
    assert (paths.video_dir / "S_02.png").exists()
    assert recorded_batches[3][1].flow_project_name == "SH-080"
    assert recorded_batches[3][1].create_new_project is False
    assert recorded_batches[3][1].model_name == "Nano Banana 3"

    r3 = Gate3Video().run(paths, ctx)
    assert r3.generated_count == 2
    assert (paths.video_dir / "S_01.mp4").read_bytes() == b"MP4_S01"
    assert (paths.video_dir / "S_02.mp4").read_bytes() == b"DATA_S_02_end_video"

    # Verificar failover parcial: acc2 solo sube S_02_start/S_02_end y solo pide S_02_end_video con Veo 3.1 - Lite
    acc2_batches = [(acc, req) for acc, req in recorded_batches if acc == "acc2"]
    assert len(acc2_batches) == 1
    acc2_req = acc2_batches[0][1]
    assert acc2_req.model_name == "Veo 3.1 - Lite"
    assert "Veo 3.1 - Lite" in acc2_req.prompt
    assert "ONLY 1" in acc2_req.prompt
    assert "ONLY 1" in recorded_batches[0][1].prompt
    assert "ONLY 1" in recorded_batches[3][1].prompt
    assert list(acc2_req.expected_outputs.keys()) == ["S_02_end_video"]
    assert [p.name for p in acc2_req.upload_assets] == ["S_02_start.png", "S_02_end.png"]


def test_gate3_splits_5_on_alt_50_credits_and_6th_on_primary(tmp_path: Path) -> None:
    proj = tmp_path / "SH-080-SPLIT"
    prompts = proj / "prompts"
    kf_dir = proj / "video" / "keyframes"
    prompts.mkdir(parents=True)
    kf_dir.mkdir(parents=True)

    anim_lines = []
    for i in range(1, 7):
        sid = f"S_{i:02d}"
        (kf_dir / f"{sid}_start.png").write_bytes(b"PNG")
        anim_lines.append(f"{i}. {sid}_start_video:\nAnimate @{sid}_start: move {i}\n")
    (prompts / "Lista_Prompts_Animaciones.txt").write_text("\n".join(anim_lines), encoding="utf-8")

    paths = WorkspacePaths.resolve(work_dir=proj)
    now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    mgr = AccountPoolManager(
        store=AccountPoolStore(tmp_path / "pool.json"),
        profiles_dir=tmp_path / "profiles",
    )
    mgr.add_account("flow_alt1", priority=2, daily_allowance=50, now=now)
    mgr.add_account(
        "flow_main",
        plan="pro",
        priority=10,
        daily_allowance=50,
        monthly_allowance=1000,
        reserved_for_long_form=True,
        now=now,
    )

    calls: List[tuple[str, AgentBatchRequest]] = []

    class FakeSplitSession:
        def __init__(self, acc):
            self.account = acc

        def sync_credits(self):
            return self.account.credits_remaining

        def run_agent_batch(self, req: AgentBatchRequest) -> AgentBatchResult:
            calls.append((self.account.account_id, req))
            saved = {}
            for name, out_p in req.expected_outputs.items():
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_bytes(b"MP4")
                saved[name] = out_p
            self.account.credits_remaining = max(
                0, self.account.credits_remaining - len(saved) * 10
            )
            return AgentBatchResult(
                saved=saved,
                failed={},
                account_id=self.account.account_id,
                credits_spent=len(saved) * 10,
                credits_after=self.account.credits_remaining,
            )

        def close(self):
            pass

    class FakeSplitAdapter:
        def open_session(self, acc, headless: bool = True):
            return FakeSplitSession(acc)

        def interactive_login(self, acc, target_url=None):
            pass

        def close_all(self):
            pass

    executor = FlowFailoverExecutor(mgr, FakeSplitAdapter(), allow_reserved=True)
    res = Gate3Video().run(paths, ExecutionContext(executor=executor))
    assert res.generated_count == 6
    assert len(calls) == 2
    assert calls[0][0] == "flow_alt1"
    assert len(calls[0][1].expected_outputs) == 5
    assert calls[1][0] == "flow_main"
    assert list(calls[1][1].expected_outputs.keys()) == ["S_06_start_video"]
    assert [p.name for p in calls[1][1].upload_assets] == ["S_06_start.png"]


def test_video_candidate_asset_names() -> None:
    from veoai_auto.flow.playwright_flow import PlaywrightFlowSession

    assert PlaywrightFlowSession._candidate_asset_names("S_01_start_video", "video") == [
        "S_01_start_video",
        "S_01_start",
    ]
    assert PlaywrightFlowSession._candidate_asset_names("S_04_end_video", "video") == [
        "S_04_end_video",
        "S_04_end",
        "S_04_start",
    ]
    assert PlaywrightFlowSession._candidate_asset_names("S_01_start", "image") == [
        "S_01_start",
    ]


def test_rewrite_prompt_mentions_for_labels() -> None:
    from veoai_auto.flow.playwright_flow import rewrite_prompt_mentions_for_labels

    prompt = (
        "1. S_02_start_video:\nAnimate @S_02_start: smooth push-in.\n"
        "2. S_04_end_video:\nAnimate from @S_04_start to @S_04_end: transition.\n"
        "3. S_03_start_video:\nAnimate @S_03_start: pan."
    )
    rewritten = rewrite_prompt_mentions_for_labels(
        prompt,
        {
            "S_02_start": "S_02_start.png",
            "S_04_start": "S_04_start.png",
            "S_04_end": "S_04_end.png",
            "S_03_start": "S_03_start",  # sin extensión -> no debe cambiar
        },
    )
    assert "@S_02_start.png:" in rewritten
    assert "@S_04_start.png to @S_04_end.png:" in rewritten
    assert "@S_03_start:" in rewritten
    assert "S_02_start_video:" in rewritten
    # Idempotente si ya tiene .png
    assert rewrite_prompt_mentions_for_labels(rewritten, {"S_02_start": "S_02_start.png"}) == rewritten


def test_sanitize_agent_prompt_and_gate3_replace_flag(tmp_path: Path) -> None:
    from veoai_auto.parsers.flow_agent import (
        AgentPromptItem,
        build_agent_batch_prompt,
        sanitize_agent_prompt_text,
    )

    raw = "PROMPT FOR FLOW AGENT:\nAnimate @S_01_start: slow push-in."
    assert "PROMPT FOR FLOW AGENT" not in sanitize_agent_prompt_text(raw)
    assert sanitize_agent_prompt_text(raw).startswith("Animate @S_01_start")

    batch_prompt = build_agent_batch_prompt(
        [AgentPromptItem(name="S_01_start_video", prompt=raw, kind="video", scene_id="S_01")],
        media_kind="video",
        aspect_ratio="9:16",
    )
    assert "PROMPT FOR FLOW AGENT" not in batch_prompt

    # Verificar replace_existing_assets=True cuando se regenera selectivamente con --scene
    proj = tmp_path / "SH-093"
    (proj / "prompts").mkdir(parents=True)
    (proj / "video" / "keyframes").mkdir(parents=True)
    (proj / "prompts" / "Lista_Prompts_Animaciones.txt").write_text(
        "1. S_01_start_video:\nAnimate @S_01_start: slow push.\n",
        encoding="utf-8",
    )
    (proj / "video" / "keyframes" / "S_01_start.png").write_bytes(b"new-kf")
    (proj / "video" / "S_01.mp4").write_bytes(b"old-video")

    paths = WorkspacePaths.resolve(work_dir=proj)
    captured_reqs: List[AgentBatchRequest] = []

    class _FakeSession:
        def sync_credits(self):
            return 50

        def run_agent_batch(self, req: AgentBatchRequest) -> AgentBatchResult:
            captured_reqs.append(req)
            out = req.expected_outputs["S_01_start_video"]
            out.write_bytes(b"new-video")
            return AgentBatchResult(saved={"S_01_start_video": out}, account_id="flow_alt1", credits_spent=10)

    class _FakeExecutor:
        def execute(self, op, **kwargs):
            from veoai_auto.core.models import AccountRecord

            acc = AccountRecord(account_id="flow_alt1", profile_dir=str(tmp_path), credits_remaining=50)
            return op(_FakeSession(), acc)

    res = Gate3Video().run(
        paths,
        ExecutionContext(
            executor=_FakeExecutor(),  # type: ignore[arg-type]
            scenes_filter=["S_01"],
        ),
    )
    assert res.generated_count == 1
    assert len(captured_reqs) == 1
    assert captured_reqs[0].replace_existing_assets is True


def test_parse_agent_prompt_file_preserves_multiline_timestamps(tmp_path: Path) -> None:
    txt = tmp_path / "Lista_Prompts_Animaciones_SH-127.txt"
    txt.write_text(
        "Generate each 8-second video animation listed below.\n\n"
        "1. S_01_start_video:\n"
        "Animate @S_01_start as a single continuous unbroken 8-second shot, no cuts:\n"
        "[00:00-00:02] Slow push-in begins.\n"
        "[00:02-00:05] Camera continues smoothly.\n"
        "[00:05-00:08] Camera eases to a hold.\n",
        encoding="utf-8",
    )

    _, items = parse_agent_prompt_file(txt, default_kind="video")
    assert len(items) == 1
    lines = items[0].prompt.splitlines()
    assert len(lines) == 4
    assert lines[0] == "Animate @S_01_start as a single continuous unbroken 8-second shot, no cuts:"
    assert lines[1].startswith("[00:00-00:02]")
    assert lines[2].startswith("[00:02-00:05]")
    assert lines[3].startswith("[00:05-00:08]")
    assert items[0].mentions == ["S_01_start"]
    assert items[0].scene_id == "S_01"

