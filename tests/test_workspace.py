"""Pruebas para resolución agnóstica de directorios (WorkspacePaths)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from veoai_auto.core.errors import ValidationError
from veoai_auto.core.workspace import WorkspacePaths


def test_resolve_with_work_dir(tmp_path: Path) -> None:
    proj = tmp_path / "MiProyecto"
    proj.mkdir()

    paths = WorkspacePaths.resolve(work_dir=proj)
    assert paths.project_name == "MiProyecto"
    assert paths.input_root == proj.resolve()
    assert paths.output_root == proj.resolve()
    assert paths.scene_keyframes == proj.resolve() / "prompts" / "scene_keyframes_9x16.md"
    assert paths.output_dir == proj.resolve() / "output"


def test_resolve_with_separate_input_and_output(tmp_path: Path) -> None:
    in_dir = tmp_path / "inputs"
    out_dir = tmp_path / "renders"
    in_dir.mkdir()

    paths = WorkspacePaths.resolve(input_dir=in_dir, output_dir=out_dir)
    assert paths.input_root == in_dir.resolve()
    assert paths.output_root == out_dir.resolve()
    assert paths.prompts_dir == in_dir.resolve() / "prompts"
    assert paths.video_dir == out_dir.resolve() / "video"
    assert not out_dir.exists()

    paths.ensure_output_dirs()
    assert paths.video_dir.exists()
    assert paths.keyframes_dir.exists()
    assert paths.sfx_library_dir.exists()


def test_resolve_with_custom_config(tmp_path: Path) -> None:
    proj = tmp_path / "CustomProj"
    (proj / "guiones").mkdir(parents=True)
    cfg_file = tmp_path / "project.json"
    cfg_file.write_text(
        json.dumps(
            {
                "project_name": "CampanaX",
                "prompts_subdir": "guiones",
                "scene_keyframes_file": "escenas.md",
                "output_subdir": "finales",
            }
        ),
        encoding="utf-8",
    )

    paths = WorkspacePaths.resolve(work_dir=proj, config_path=cfg_file)
    assert paths.project_name == "CampanaX"
    assert paths.scene_keyframes == proj.resolve() / "guiones" / "escenas.md"
    assert paths.output_dir == proj.resolve() / "finales"


def test_validate_gate_inputs_detects_missing(tmp_path: Path) -> None:
    proj = tmp_path / "EmptyProj"
    proj.mkdir()
    paths = WorkspacePaths.resolve(work_dir=proj)

    errors = paths.validate_gate_inputs([1, 2, 3, 4, 5])
    assert len(errors) == 3  # Gate 1 es opcional (0..N); faltan Gate 2, Gate 3 y Gate 4

    errors_gate5_only = paths.validate_gate_inputs([5])
    assert len(errors_gate5_only) == 1


def test_resolve_nonexistent_input_dir_raises(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        WorkspacePaths.resolve(input_dir=tmp_path / "no_existe")

