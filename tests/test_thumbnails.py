"""Pruebas unitarias y CLI para el generador de portadas 16:9 (Largos) y 9:16 (Shorts)."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import List

from typer.testing import CliRunner

from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.flow.adapter import FlowResult
from veoai_auto.gates.base import ExecutionContext
from veoai_auto.gates.gate5_montage import Gate5Montage
from veoai_auto.main import app
from veoai_auto.media.thumbnails import (
    ThumbnailSpec,
    build_html_template,
    generate_project_thumbnails,
    image_to_data_uri,
    load_brand_config,
    parse_long_thumbnail_variants,
    parse_short_thumbnail_variant,
)

runner = CliRunner()

# PNG válido 1x1 píxel (sin depender de Pillow en tests)
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _create_dummy_png(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_TINY_PNG)
    return path


def _mock_playwright_renderer(monkeypatch) -> List[ThumbnailSpec]:
    rendered: List[ThumbnailSpec] = []

    def _fake_render(spec: ThumbnailSpec) -> bool:
        data_uri = image_to_data_uri(spec.image_path)
        logo_uri = (
            image_to_data_uri(spec.logo_path)
            if spec.logo_path and spec.logo_path.exists()
            else None
        )
        html_doc = build_html_template(spec, data_uri, logo_data_uri=logo_uri)
        assert "<!DOCTYPE html>" in html_doc
        spec.output_path.parent.mkdir(parents=True, exist_ok=True)
        spec.output_path.write_bytes(_TINY_PNG)
        rendered.append(spec)
        return True

    monkeypatch.setattr("veoai_auto.media.thumbnails.render_with_playwright", _fake_render)
    return rendered


def test_parse_long_and_short_thumbnail_specs(tmp_path: Path) -> None:
    # 1) Episodio largo con prompts/thumbnail_16x9.md
    ep = tmp_path / "MI_CANAL" / "assets" / "EP-001"
    (ep / "prompts").mkdir(parents=True)
    (ep / "prompts" / "thumbnail_16x9.md").write_text(
        """# THUMBNAIL CONCEPTS 16:9 — EP-001
## Concepto A — Misterio
- **Texto Sugerido de Portada:** `DOBLARON EL TIEMPO`
### Prompt de Generación
```text
Cinematic dark arctic lab, dramatic cyan reflections, no text --ar 16:9
```
## Concepto B — Anomalía
- **Texto Sugerido de Portada:** `PROHIBIDO EN 1990`
### Prompt de Generación
```text
Snowbound bunker under aurora rings, no text --ar 16:9
```
## Concepto C — Evidencia
- **Texto Sugerido de Portada:** `ARCHIVO DIKSON 1990`
### Prompt de Generación
```text
Macro shot of yellowed notebook and green oscilloscope, no text --ar 16:9
```
""",
        encoding="utf-8",
    )
    ep_paths = WorkspacePaths.resolve(work_dir=ep)
    long_plans = parse_long_thumbnail_variants(ep_paths)
    assert len(long_plans) == 3
    assert [p.variant_id for p in long_plans] == ["A", "B", "C"]
    assert long_plans[0].line1 == "DOBLARON"
    assert long_plans[0].line2 == "EL TIEMPO"
    assert "Cinematic dark arctic lab" in (long_plans[0].bg_prompt or "")
    assert long_plans[1].accent == "cyan"
    assert long_plans[2].output_path.name == "thumb_C_16x9.png"

    # 2) Short con publishing/metadata.md
    sh = tmp_path / "MI_CANAL" / "assets" / "SH-086"
    (sh / "publishing").mkdir(parents=True)
    (sh / "publishing" / "metadata.md").write_text(
        """## 6. Portada / Frame Recomendado
- **Escena sugerida:** Fotograma final de `S_04` o `S_01`.
- **Texto visual (Overlay):** "300 ESFERAS"
""",
        encoding="utf-8",
    )
    sh_paths = WorkspacePaths.resolve(work_dir=sh)
    short_plan = parse_short_thumbnail_variant(sh_paths)
    assert short_plan.variant_id == "cover"
    assert short_plan.fmt == "9:16"
    assert short_plan.suggested_scene == "S_04_end"
    assert short_plan.line1 == "300"
    assert short_plan.line2 == "ESFERAS"
    assert short_plan.badge == ""
    assert short_plan.output_path.name == "cover_9x16.png"

    # 3) Identidad agnóstica inferida desde carpeta padre de assets/
    brand = load_brand_config(work_dir=sh)
    assert brand.tag == "MI_CANAL"


def test_load_brand_config_from_json_and_html_logo(tmp_path: Path) -> None:
    canal = tmp_path / "OTRO_CANAL"
    ep = canal / "assets" / "SH-001"
    ep.mkdir(parents=True)
    logo = _create_dummy_png(canal / "imagenes_canal" / "logo.png")
    bg = _create_dummy_png(ep / "video" / "keyframes" / "S_01_start.png")
    (canal / "thumbnail_config.json").write_text(
        json.dumps(
            {
                "tag": "OTRO CANAL // EXPEDIENTE",
                "default_accent": "cyan",
                "badge_style": "dark",
                "logo_path": "imagenes_canal/logo.png",
            }
        ),
        encoding="utf-8",
    )
    brand = load_brand_config(work_dir=ep)
    assert brand.tag == "OTRO CANAL // EXPEDIENTE"
    assert brand.default_accent == "cyan"
    assert brand.badge_style == "dark"
    assert brand.logo_path == logo.resolve()

    spec = ThumbnailSpec(
        image_path=bg,
        output_path=ep / "thumbnails" / "cover_9x16.png",
        fmt="9:16",
        line1="300",
        line2="ESFERAS",
        tag=brand.tag,
        logo_path=brand.logo_path,
        badge="SH-001",
    )
    doc = build_html_template(
        spec,
        image_to_data_uri(bg),
        logo_data_uri=image_to_data_uri(logo),
    )
    assert "OTRO CANAL // EXPEDIENTE" in doc
    assert "tag-logo" in doc
    assert "1080px" in doc and "1920px" in doc


def test_generate_project_thumbnails_short_and_long_keyframes_and_flow(
    tmp_path: Path, monkeypatch
) -> None:
    rendered = _mock_playwright_renderer(monkeypatch)

    # Short (9:16) desde keyframes ($0)
    sh = tmp_path / "CANAL" / "assets" / "SH-086"
    (sh / "publishing").mkdir(parents=True)
    (sh / "publishing" / "metadata.md").write_text(
        '- **Escena sugerida:** Fotograma final de `S_04`.\n- **Texto visual (Overlay):** "300 ESFERAS"\n',
        encoding="utf-8",
    )
    kf_s4 = _create_dummy_png(sh / "video" / "keyframes" / "S_04_end.png")
    sh_paths = WorkspacePaths.resolve(work_dir=sh)

    res_sh = generate_project_thumbnails(
        sh_paths, is_long_form=False, source="keyframes", engine="playwright"
    )
    assert len(res_sh) == 1
    assert res_sh[0].image_source == kf_s4.resolve()
    assert res_sh[0].cached is False
    assert rendered[-1].fmt == "9:16"
    assert res_sh[0].output_path.exists()

    # Segunda ejecución sin --force debe retornar caché
    res_sh_cached = generate_project_thumbnails(
        sh_paths, is_long_form=False, source="keyframes", engine="playwright"
    )
    assert res_sh_cached[0].cached is True

    # Largo (16:9) desde Google Flow (--source flow) con executor simulado
    ep = tmp_path / "CANAL" / "assets" / "EP-002"
    (ep / "prompts").mkdir(parents=True)
    (ep / "prompts" / "thumbnail_16x9.md").write_text(
        """## Concepto A
- **Texto Sugerido de Portada:** `MISTERIO SOLAR`
```text
Prompt A 16:9
```
## Concepto B
- **Texto Sugerido de Portada:** `SEÑAL PROHIBIDA`
```text
Prompt B 16:9
```
## Concepto C
- **Texto Sugerido de Portada:** `ARCHIVO OCULTO`
```text
Prompt C 16:9
```
""",
        encoding="utf-8",
    )
    ep_paths = WorkspacePaths.resolve(work_dir=ep)
    generated_prompts: List[str] = []

    class _FakeSession:
        def generate_image(self, req):
            generated_prompts.append(req.prompt)
            _create_dummy_png(req.output_path)
            return FlowResult(output_path=req.output_path, account_id="flow_main", credits_spent=0)

    class _FakeExecutor:
        def execute(self, fn, **kwargs):
            return fn(_FakeSession(), None)

    res_ep = generate_project_thumbnails(
        ep_paths,
        is_long_form=True,
        source="flow",
        engine="playwright",
        executor=_FakeExecutor(),  # type: ignore[arg-type]
    )
    assert len(res_ep) == 3
    assert generated_prompts == ["Prompt A 16:9", "Prompt B 16:9", "Prompt C 16:9"]
    for item in res_ep:
        assert item.source_mode == "flow"
        assert item.output_path.exists()


def test_cli_thumbnail_individual_and_gate5_thumbnails_step(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VEOAI_HOME", str(tmp_path / ".veoai"))
    _mock_playwright_renderer(monkeypatch)
    bg = _create_dummy_png(tmp_path / "frame.png")
    out = tmp_path / "out_thumb.png"

    r_ind = runner.invoke(
        app,
        [
            "thumbnail",
            "--image",
            str(bg),
            "--output",
            str(out),
            "--format",
            "16:9",
            "--line1",
            "SECRETO",
            "--line2",
            "DEL ARTICO",
            "--badge",
            "1990",
            "--engine",
            "playwright",
            "--json",
        ],
    )
    assert r_ind.exit_code == 0, r_ind.output
    data = json.loads(r_ind.output)
    assert data["engine"] == "playwright"
    assert out.exists()

    # Gate 5 con --montage-step thumbnails
    sh = tmp_path / "SH-099"
    _create_dummy_png(sh / "video" / "keyframes" / "S_01_start.png")
    paths = WorkspacePaths.resolve(work_dir=sh)
    ctx = ExecutionContext(montage_step="thumbnails", thumbnail_engine="playwright")
    g5_res = Gate5Montage().run(paths, ctx)
    assert g5_res.generated_count == 1
    assert (sh / "thumbnails" / "cover_9x16.png").exists()
