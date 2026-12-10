"""Comando CLI `veoai thumbnail` para generar portadas 16:9 (Largos) y 9:16 (Shorts)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from veoai_auto.accounts.failover import FlowFailoverExecutor
from veoai_auto.accounts.pool import AccountPoolManager
from veoai_auto.core.errors import ValidationError
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.flow.playwright_flow import PlaywrightFlowAdapter
from veoai_auto.media.thumbnails import (
    ThumbnailSpec,
    generate_flow_background,
    generate_project_thumbnails,
    generate_thumbnail,
    load_brand_config,
)

console = Console()


def thumbnail_command(
    work_dir: Optional[Path] = typer.Option(
        None, "--work-dir", "-w", help="Directorio del episodio o short para modo automático."
    ),
    project_type: str = typer.Option(
        "auto", "--project-type", help="Tipo de proyecto en modo automático: auto, short o long."
    ),
    source: str = typer.Option(
        "keyframes",
        "--source",
        help="Origen de imagen base: 'keyframes' (costo $0) o 'flow' (genera fondo en Google Flow).",
    ),
    image: Optional[Path] = typer.Option(
        None, "--image", "-i", help="Imagen base manual (.png/.jpg) para modo individual."
    ),
    bg_prompt: Optional[str] = typer.Option(
        None,
        "--bg-prompt",
        help="Prompt para generar la imagen base en Google Flow (modo individual).",
    ),
    output: Optional[Path] = typer.Option(
        None, "--output", "-o", help="Ruta de salida del PNG (obligatoria en modo individual)."
    ),
    fmt: str = typer.Option(
        "16:9", "--format", "-f", help="Formato en modo individual: 16:9 (1280x720) o 9:16 (1080x1920)."
    ),
    line1: str = typer.Option("", "--line1", help="Línea 1 del titular (blanco puro)."),
    line2: str = typer.Option("", "--line2", help="Línea 2 gancho (color acento)."),
    accent: Optional[str] = typer.Option(
        None, "--accent", help="Color de acento en Línea 2: amber, cyan o white."
    ),
    badge: str = typer.Option("", "--badge", help="Texto de la placa inclinada inferior."),
    badge_style: Optional[str] = typer.Option(
        None, "--badge-style", help="Estilo de la placa inferior: red o dark."
    ),
    tag: Optional[str] = typer.Option(
        None, "--tag", help="Sello superior de marca/archivo (vacío para omitir)."
    ),
    logo: Optional[Path] = typer.Option(
        None, "--logo", help="Imagen de logo opcional para mostrar junto al sello superior."
    ),
    brand_config: Optional[Path] = typer.Option(
        None, "--brand-config", help="Archivo JSON de identidad visual (thumbnail_config.json)."
    ),
    arrow: str = typer.Option(
        "none", "--arrow", help="Flecha focal SVG: none, right, up-right, down-right o down."
    ),
    focus_x: int = typer.Option(68, "--focus-x", min=0, max=100, help="Encuadre horizontal (0-100)."),
    focus_y: int = typer.Option(48, "--focus-y", min=0, max=100, help="Encuadre vertical (0-100)."),
    vignette: float = typer.Option(0.90, "--vignette", min=0.0, max=1.0, help="Opacidad de viñeta."),
    engine: str = typer.Option(
        "auto", "--engine", help="Motor de renderizado: auto, playwright o pillow."
    ),
    force: bool = typer.Option(
        False, "--force", help="Regenera portadas/fondos aunque ya existan en caché."
    ),
    headed: bool = typer.Option(
        False, "--headed", help="Muestra el navegador si se generan fondos en Google Flow."
    ),
    json_output: bool = typer.Option(False, "--json", help="Salida en formato JSON."),
) -> None:
    """Genera portadas 16:9 (Largos) o 9:16 (Shorts) desde keyframes ($0) o Google Flow."""
    source_norm = source.strip().lower()
    if source_norm not in ("keyframes", "flow"):
        raise ValidationError("--source debe ser 'keyframes' o 'flow'.")
    engine_norm = engine.strip().lower()
    if engine_norm not in ("auto", "playwright", "pillow"):
        raise ValidationError("--engine debe ser 'auto', 'playwright' o 'pillow'.")

    # Modo 1: Individual (--image o --bg-prompt)
    if image is not None or bg_prompt is not None:
        if fmt not in ("16:9", "9:16"):
            raise ValidationError("--format debe ser '16:9' o '9:16'.")
        if output is None:
            raise ValidationError("En modo individual debes indicar --output.")

        brand = load_brand_config(work_dir=work_dir, config_path=brand_config)
        effective_logo = logo.expanduser().resolve() if logo else brand.logo_path
        effective_tag = brand.tag if tag is None else tag
        effective_accent = accent or brand.default_accent
        effective_badge_style = badge_style or brand.badge_style

        resolved_output = output.expanduser().resolve()
        source_mode = "manual"

        if image is not None:
            bg_path = image.expanduser().resolve()
            if not bg_path.exists():
                raise ValidationError(f"Imagen base no encontrada: {bg_path}")
        else:
            # Generar fondo dedicado en Google Flow (0 créditos de imagen)
            bg_path = resolved_output.with_name(f"{resolved_output.stem}_bg.png")
            adapter = PlaywrightFlowAdapter(headless=not headed)
            executor = FlowFailoverExecutor(
                pool_manager=AccountPoolManager(),
                flow_adapter=adapter,
                headless=not headed,
            )
            try:
                generate_flow_background(
                    prompt=bg_prompt or "",
                    output_path=bg_path,
                    fmt=fmt,
                    project_name=work_dir.name if work_dir else resolved_output.stem,
                    executor=executor,
                    force=force,
                )
            finally:
                adapter.close_all()
            source_mode = "flow"

        spec = ThumbnailSpec(
            image_path=bg_path,
            output_path=resolved_output,
            fmt=fmt,
            line1=line1,
            line2=line2,
            accent=effective_accent,
            badge=badge,
            badge_style=effective_badge_style,
            tag=effective_tag,
            logo_path=effective_logo,
            arrow=arrow,
            focus_x=focus_x,
            focus_y=focus_y,
            vignette_strength=vignette,
            palette=brand.palette,
        )
        used_engine = generate_thumbnail(spec, engine=engine_norm)
        payload = {
            "mode": "individual",
            "output_path": str(resolved_output),
            "image_source": str(bg_path),
            "source_mode": source_mode,
            "format": fmt,
            "engine": used_engine,
        }
        if json_output:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
            return
        console.print(
            f"[green]✓ Portada generada ({used_engine}, {fmt}):[/green] {resolved_output}"
        )
        return

    # Modo 2: Automático por episodio / short (--work-dir)
    if work_dir is None:
        raise ValidationError(
            "Debes indicar --work-dir para modo automático, o --image / --bg-prompt con --output para modo individual."
        )

    paths = WorkspacePaths.resolve(work_dir=work_dir)
    pt = project_type.strip().lower()
    if pt == "long":
        is_long = True
    elif pt == "short":
        is_long = False
    else:
        is_long = paths.is_long_form_project()

    brand = load_brand_config(work_dir=paths.input_root, config_path=brand_config)
    if tag is not None:
        brand.tag = tag
    if logo is not None:
        brand.logo_path = logo.expanduser().resolve()
    if accent is not None:
        brand.default_accent = accent
    if badge_style is not None:
        brand.badge_style = badge_style

    adapter: Optional[PlaywrightFlowAdapter] = None
    executor: Optional[FlowFailoverExecutor] = None
    if source_norm == "flow":
        adapter = PlaywrightFlowAdapter(headless=not headed)
        executor = FlowFailoverExecutor(
            pool_manager=AccountPoolManager(),
            flow_adapter=adapter,
            headless=not headed,
            allow_reserved=is_long,
            prefer_reserved=is_long,
            require_reserved=is_long,
        )

    progress_cb = None if json_output else (lambda msg: console.print(f"[dim]{msg}[/dim]"))
    try:
        results = generate_project_thumbnails(
            paths,
            is_long_form=is_long,
            source=source_norm,
            engine=engine_norm,
            force=force,
            brand=brand,
            executor=executor,
            on_progress=progress_cb,
        )
    finally:
        if adapter is not None:
            adapter.close_all()

    if json_output:
        payload = {
            "mode": "project",
            "project": paths.project_name,
            "project_type": "long" if is_long else "short",
            "thumbnails": [
                {
                    "variant_id": r.variant_id,
                    "output_path": str(r.output_path),
                    "image_source": str(r.image_source),
                    "source_mode": r.source_mode,
                    "engine": r.engine,
                    "cached": r.cached,
                }
                for r in results
            ],
        }
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    table = Table(title=f"Portadas — {paths.project_name}")
    table.add_column("Variante", style="cyan")
    table.add_column("Origen")
    table.add_column("Motor")
    table.add_column("Archivo")
    for r in results:
        table.add_row(
            r.variant_id,
            r.source_mode,
            "caché" if r.cached else r.engine,
            str(r.output_path),
        )
    console.print(table)

