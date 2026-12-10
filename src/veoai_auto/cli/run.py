"""Comando CLI `run` para ejecutar el pipeline por compuertas (1 a 5)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from veoai_auto.accounts.credit_sync import run_daily_credit_check
from veoai_auto.accounts.failover import FlowFailoverExecutor
from veoai_auto.accounts.pool import AccountPoolManager
from veoai_auto.cli.accounts import render_accounts_table
from veoai_auto.core.models import AccountRecord
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.flow.adapter import AspectRatio, VideoMode, VideoResolution
from veoai_auto.flow.playwright_flow import PlaywrightFlowAdapter
from veoai_auto.gates.base import ExecutionContext
from veoai_auto.gates.orchestrator import PipelineOrchestrator, resolve_gate_range

console = Console()


def run_command(
    work_dir: Optional[Path] = typer.Option(
        None, "--work-dir", "-w", help="Directorio raíz del proyecto multimedia."
    ),
    input_dir: Optional[Path] = typer.Option(
        None, "--input-dir", "-i", help="Directorio de entrada personalizado."
    ),
    output_dir: Optional[Path] = typer.Option(
        None, "--output-dir", "-o", help="Directorio de salida personalizado."
    ),
    config: Optional[Path] = typer.Option(
        None, "--config", "-c", help="Archivo JSON de mapeo de rutas del proyecto."
    ),
    gate: Optional[str] = typer.Option(
        "all", "--gate", "-g", help="Compuertas a ejecutar (ej. '1', '1,2', 'all')."
    ),
    from_gate: Optional[int] = typer.Option(
        None, "--from-gate", help="Compuerta inicial del rango."
    ),
    to_gate: Optional[int] = typer.Option(
        None, "--to-gate", help="Compuerta final del rango."
    ),
    video_mode: VideoMode = typer.Option(
        VideoMode.MIXED, "--video-mode", help="Modo de video: mixed, fast o standard."
    ),
    resolution: VideoResolution = typer.Option(
        VideoResolution.RES_1080P,
        "--resolution",
        help="Resolución de descarga de video: 1080p (mejorada), 720p (original) o 4k.",
    ),
    audio_step: str = typer.Option(
        "all", "--audio-step", help="Etapa de Compuerta 4: music, sfx, voices o all."
    ),
    montage_step: str = typer.Option(
        "all", "--montage-step", help="Etapa de Compuerta 5: subtitles, render, thumbnails o all."
    ),
    thumbnail_source: str = typer.Option(
        "keyframes",
        "--thumbnail-source",
        help="Origen de imagen base para portadas en Compuerta 5: keyframes ($0) o flow.",
    ),
    thumbnail_engine: str = typer.Option(
        "auto",
        "--thumbnail-engine",
        help="Motor de renderizado para portadas: auto, playwright o pillow.",
    ),
    gcp_project: Optional[str] = typer.Option(
        None, "--gcp-project", help="Google Cloud Project ID para Vertex AI Lyria."
    ),
    sfx_library_dir: Optional[Path] = typer.Option(
        None, "--sfx-library-dir", help="Librería compartida de SFX reutilizables."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Simula el plan de compuertas y estima créditos sin ejecutar."
    ),
    force: bool = typer.Option(
        False, "--force", help="Ignora caché local y regenera artefactos existentes."
    ),
    scene: Optional[str] = typer.Option(
        None,
        "--scene",
        "--scenes",
        help="Regenera solo las escenas indicadas separadas por coma (ej. S_02,S_03).",
    ),
    headed: bool = typer.Option(
        False, "--headed", help="Muestra la ventana del navegador durante la ejecución."
    ),
    project_type: str = typer.Option(
        "short", "--project-type", help="Tipo de proyecto: 'short' o 'long' (8-10 min)."
    ),
    allow_primary: bool = typer.Option(
        False,
        "--allow-primary",
        help="Autoriza usar la cuenta principal reservada si las alternativas se agotan.",
    ),
    keep_flow_projects: bool = typer.Option(
        False,
        "--keep-flow-projects",
        help="Conserva los proyectos temporales en Google Flow tras descargar cada archivo.",
    ),
    burn_subs: Optional[bool] = typer.Option(
        None,
        "--burn-subs/--no-burn-subs",
        help="Quema subtítulos en el video (por defecto: sí en Shorts, no en Videos Largos).",
    ),
    whisper_model: str = typer.Option(
        "small",
        "--whisper-model",
        help="Modelo faster-whisper para subtítulos en Compuerta 5 (ej. small, medium).",
    ),
    keep_clip_audio: bool = typer.Option(
        True,
        "--clip-audio/--no-clip-audio",
        help="Conserva y mezcla el sonido nativo de los clips .mp4 de Google Flow (por defecto: sí).",
    ),
    skip_credit_check: bool = typer.Option(
        False,
        "--skip-credit-check",
        help="Omite la validación diaria automática de créditos en Google Flow.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Salida en formato JSON."),
) -> None:
    """Ejecuta el pipeline multimedia por compuertas sobre un directorio agnóstico."""
    paths = WorkspacePaths.resolve(
        work_dir=work_dir,
        input_dir=input_dir,
        output_dir=output_dir,
        config_path=config,
        sfx_library_dir=sfx_library_dir,
    )
    orchestrator = PipelineOrchestrator()
    gate_numbers = resolve_gate_range(
        gate=gate,
        from_gate=from_gate,
        to_gate=to_gate,
        available_gates=orchestrator.available_numbers(),
    )

    scenes_filter = (
        [s.strip() for s in scene.split(",") if s.strip()] if scene else None
    )
    is_long = project_type.strip().lower() == "long" or paths.is_long_form_project()
    long_ar = AspectRatio.LANDSCAPE if is_long else AspectRatio.PORTRAIT

    if dry_run:
        ctx = ExecutionContext(
            video_mode=video_mode,
            video_resolution=resolution,
            force=force,
            keyframe_aspect_ratio=long_ar,
            video_aspect_ratio=long_ar,
            gcp_project=gcp_project,
            audio_step=audio_step,
            montage_step=montage_step,
            scenes_filter=scenes_filter,
            is_long_form=is_long,
            thumbnail_source=thumbnail_source,
            thumbnail_engine=thumbnail_engine,
        )
        plans = orchestrator.plan(paths, gate_numbers, ctx)
        pool_credits = AccountPoolManager().total_available_credits()
        total_est = sum(p.estimated_credits for p in plans)

        if json_output:
            payload = {
                "dry_run": True,
                "project": paths.project_name,
                "gates": [
                    {
                        "gate_number": p.gate_number,
                        "name": p.name,
                        "pending": p.pending_count,
                        "cached": p.cached_count,
                        "estimated_credits": p.estimated_credits,
                        "items": [i.model_dump(mode="json") for i in p.items],
                    }
                    for p in plans
                ],
                "total_estimated_credits": total_est,
                "pool_available_credits": pool_credits,
                "sufficient_credits": pool_credits >= total_est,
            }
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
            return

        table = Table(title=f"Dry-Run — {paths.project_name}")
        table.add_column("Compuerta", style="cyan")
        table.add_column("Pendientes", justify="right")
        table.add_column("Cacheados", justify="right")
        table.add_column("Créditos Est.", justify="right")

        for p in plans:
            table.add_row(
                f"{p.gate_number}. {p.name}",
                str(p.pending_count),
                str(p.cached_count),
                str(p.estimated_credits),
            )
        console.print(table)
        console.print(
            f"Créditos estimados: [bold]{total_est}[/bold] | "
            f"Disponibles en pool: [bold]{pool_credits}[/bold]"
        )
        return

    pool_manager = AccountPoolManager()
    if not skip_credit_check and pool_manager.needs_daily_credit_check():
        if not json_output:
            console.print(
                "[cyan]Validación diaria de créditos:[/cyan] "
                "consultando saldo real de las cuentas en Google Flow (modo oculto)..."
            )
        progress_cb = None if json_output else (lambda msg: console.print(f"[dim]{msg}[/dim]"))
        check_result = run_daily_credit_check(
            pool_manager,
            force=False,
            headless=True,
            on_progress=progress_cb,
        )
        if check_result.executed and not json_output:
            for outcome in check_result.outcomes:
                if outcome.error:
                    console.print(f"[yellow]⚠ {outcome.account_id}:[/yellow] {outcome.error}")
            render_accounts_table(
                console,
                pool_manager.list_accounts(),
                pool_manager,
                title=f"Validación Diaria de Créditos ({check_result.check_date})",
            )

    use_reserved = allow_primary or is_long

    def _ask_primary(acc: AccountRecord) -> bool:
        if json_output or not sys.stdin.isatty():
            return False
        return typer.confirm(
            f"Las cuentas alternativas se quedaron sin créditos. "
            f"¿Autorizas usar la cuenta principal reservada '{acc.account_id}' "
            f"(saldo: {acc.credits_remaining})?",
            default=False,
        )

    adapter = PlaywrightFlowAdapter(headless=not headed, keep_projects=keep_flow_projects)
    executor = FlowFailoverExecutor(
        pool_manager=pool_manager,
        flow_adapter=adapter,
        headless=not headed,
        allow_reserved=use_reserved,
        prefer_reserved=is_long,
        require_reserved=is_long,
        approval_callback=_ask_primary,
    )
    ctx = ExecutionContext(
        executor=executor,
        video_mode=video_mode,
        video_resolution=resolution,
        force=force,
        keyframe_aspect_ratio=long_ar,
        video_aspect_ratio=long_ar,
        gcp_project=gcp_project,
        audio_step=audio_step,
        montage_step=montage_step,
        scenes_filter=scenes_filter,
        is_long_form=is_long,
        burn_subs=burn_subs,
        whisper_model=whisper_model,
        keep_clip_audio=keep_clip_audio,
        thumbnail_source=thumbnail_source,
        thumbnail_engine=thumbnail_engine,
    )
    try:
        results = orchestrator.run(paths, gate_numbers, ctx)
    finally:
        adapter.close_all()

    if json_output:
        payload = [
            {
                "gate_number": r.gate_number,
                "name": r.name,
                "generated": r.generated_count,
                "cached": r.cached_count,
                "failed": r.failed_count,
                "results": [item.model_dump(mode="json") for item in r.results],
            }
            for r in results
        ]
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    for r in results:
        console.print(
            f"[bold]Compuerta {r.gate_number} ({r.name}):[/bold] "
            f"[green]{r.generated_count} generados[/green], "
            f"[cyan]{r.cached_count} cacheados[/cyan], "
            f"[red]{r.failed_count} fallidos[/red]"
        )
        for item in r.results:
            if item.status == "FAILED":
                acc_tag = f" [cuenta: {item.account_id}]" if item.account_id else ""
                console.print(f"  [red]✗ {item.item_id}{acc_tag}:[/red] {item.message}")

