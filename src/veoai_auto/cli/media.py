"""Comandos unitarios CLI: `image`, `video` y `one-shot` sobre Google Flow."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import List, Optional

import typer
from rich.console import Console

from veoai_auto.accounts.failover import FlowFailoverExecutor
from veoai_auto.accounts.pool import AccountPoolManager
from veoai_auto.core.models import AccountRecord
from veoai_auto.flow.adapter import (
    AspectRatio,
    FlowResult,
    ImageRequest,
    MusicRequest,
    VideoMode,
    VideoRequest,
    VideoResolution,
)
from veoai_auto.flow.playwright_flow import PlaywrightFlowAdapter

console = Console()


def _make_approval_cb(json_output: bool):
    def _ask(acc: AccountRecord) -> bool:
        if json_output or not sys.stdin.isatty():
            return False
        return typer.confirm(
            f"Las cuentas alternativas se agotaron. ¿Usar la cuenta principal '{acc.account_id}'?",
            default=False,
        )

    return _ask


def _run_image(
    req: ImageRequest,
    headed: bool,
    json_output: bool,
    allow_primary: bool = False,
) -> None:
    req.validate_files()
    adapter = PlaywrightFlowAdapter(headless=not headed)
    executor = FlowFailoverExecutor(
        pool_manager=AccountPoolManager(),
        flow_adapter=adapter,
        headless=not headed,
        allow_reserved=allow_primary,
        approval_callback=_make_approval_cb(json_output),
    )
    try:
        is_regen = req.output_path.exists() and req.output_path.stat().st_size > 0
        result: FlowResult = executor.execute(
            lambda session, _acc: session.generate_image(req),
            estimated_credits=0,
            operation_name="image",
            project_name=req.output_path.parent.name,
            is_regeneration=is_regen,
        )
    finally:
        adapter.close_all()

    if json_output:
        typer.echo(json.dumps(result.model_dump(mode="json"), indent=2))
        return
    console.print(
        f"[green]Imagen generada:[/green] {result.output_path} "
        f"(cuenta: {result.account_id}, saldo: {result.credits_after}, gastados: {result.credits_spent})"
    )


def _run_video(
    req: VideoRequest,
    headed: bool,
    json_output: bool,
    allow_primary: bool = False,
) -> None:
    req.validate_files()
    adapter = PlaywrightFlowAdapter(headless=not headed)
    executor = FlowFailoverExecutor(
        pool_manager=AccountPoolManager(),
        flow_adapter=adapter,
        headless=not headed,
        allow_reserved=allow_primary,
        approval_callback=_make_approval_cb(json_output),
    )
    try:
        is_regen = req.output_path.exists() and req.output_path.stat().st_size > 0
        result: FlowResult = executor.execute(
            lambda session, _acc: session.generate_video(req),
            estimated_credits=10,
            operation_name="video",
            model_name=req.model_name or req.effective_mode().value,
            project_name=req.output_path.parent.name,
            is_regeneration=is_regen,
        )
    finally:
        adapter.close_all()

    if json_output:
        typer.echo(json.dumps(result.model_dump(mode="json"), indent=2))
        return
    console.print(
        f"[green]Video generado:[/green] {result.output_path} "
        f"(cuenta: {result.account_id}, saldo: {result.credits_after}, gastados: {result.credits_spent})"
    )


def image_command(
    prompt: str = typer.Option(..., "--prompt", "-p", help="Prompt de la imagen."),
    output: Path = typer.Option(..., "--output", "-o", help="Ruta de archivo PNG salida."),
    aspect_ratio: AspectRatio = typer.Option(
        AspectRatio.PORTRAIT, "--aspect-ratio", "--ar", help="Relación de aspecto."
    ),
    model: Optional[str] = typer.Option(
        None,
        "--model",
        help="Modelo vigente de imagen (Nano Banana 2.1, Nano Banana 2 Lite, Nano Banana Pro).",
    ),
    ref: Optional[List[Path]] = typer.Option(
        None, "--ref", help="Imágenes de referencia (puede repetirse)."
    ),
    source: Optional[Path] = typer.Option(
        None, "--source", help="Imagen base para variación (i2i)."
    ),
    variations: int = typer.Option(1, "--variations", min=1, max=4, help="Variaciones."),
    headed: bool = typer.Option(False, "--headed", help="Mostrar ventana del navegador."),
    json_output: bool = typer.Option(False, "--json", help="Salida en formato JSON."),
    allow_primary: bool = typer.Option(
        False,
        "--allow-primary",
        help="Permitir usar la cuenta principal reservada si las alternativas se agotan.",
    ),
) -> None:
    """Genera o varía una imagen en Google Flow con failover multi-cuenta."""
    req = ImageRequest(
        prompt=prompt,
        output_path=output.expanduser().resolve(),
        aspect_ratio=aspect_ratio,
        model_name=model,
        reference_images=ref or [],
        source_image=source,
        variations=variations,
    )
    _run_image(req, headed=headed, json_output=json_output, allow_primary=allow_primary)


def video_command(
    prompt: str = typer.Option(..., "--prompt", "-p", help="Prompt de movimiento."),
    output: Path = typer.Option(..., "--output", "-o", help="Ruta de archivo MP4 salida."),
    aspect_ratio: AspectRatio = typer.Option(
        AspectRatio.PORTRAIT, "--aspect-ratio", "--ar", help="Relación de aspecto."
    ),
    mode: VideoMode = typer.Option(
        VideoMode.MIXED, "--mode", "-m", help="Modo de video: fast, standard o mixed."
    ),
    resolution: VideoResolution = typer.Option(
        VideoResolution.RES_1080P,
        "--resolution",
        help="Resolución de descarga: 1080p (mejorada), 720p (original) o 4k.",
    ),
    model: Optional[str] = typer.Option(
        None,
        "--model",
        help="Modelo vigente de video ('Veo 3.1 - Lite' o 'Omni 1.2 Flash').",
    ),
    start_frame: Optional[Path] = typer.Option(
        None, "--start-frame", help="Imagen de fotograma inicial."
    ),
    end_frame: Optional[Path] = typer.Option(
        None, "--end-frame", help="Imagen de fotograma final."
    ),
    extend_from: Optional[Path] = typer.Option(
        None, "--extend-from", help="Video MP4 previo a extender."
    ),
    variations: int = typer.Option(1, "--variations", min=1, max=4, help="Variaciones."),
    headed: bool = typer.Option(False, "--headed", help="Mostrar ventana del navegador."),
    json_output: bool = typer.Option(False, "--json", help="Salida en formato JSON."),
    allow_primary: bool = typer.Option(
        False,
        "--allow-primary",
        help="Permitir usar la cuenta principal reservada si las alternativas se agotan.",
    ),
) -> None:
    """Genera o extiende un video en Google Flow con failover multi-cuenta."""
    req = VideoRequest(
        prompt=prompt,
        output_path=output.expanduser().resolve(),
        aspect_ratio=aspect_ratio,
        video_mode=mode,
        resolution=resolution,
        model_name=model,
        start_frame=start_frame,
        end_frame=end_frame,
        extend_from_video=extend_from,
        variations=variations,
    )
    _run_video(req, headed=headed, json_output=json_output, allow_primary=allow_primary)


def one_shot_command(
    prompt: str = typer.Option(..., "--prompt", "-p", help="Prompt de generación."),
    output_dir: Path = typer.Option(
        ..., "--output-dir", "-o", help="Carpeta destino donde guardar el archivo."
    ),
    media_type: str = typer.Option(
        "video", "--type", help="Tipo de salida: 'video' o 'image'."
    ),
    name: str = typer.Option("one_shot", "--name", help="Nombre base del archivo."),
    aspect_ratio: AspectRatio = typer.Option(
        AspectRatio.PORTRAIT, "--aspect-ratio", "--ar", help="Relación de aspecto."
    ),
    mode: VideoMode = typer.Option(
        VideoMode.FAST, "--mode", "-m", help="Modo de video (si aplica)."
    ),
    headed: bool = typer.Option(False, "--headed", help="Mostrar ventana del navegador."),
    json_output: bool = typer.Option(False, "--json", help="Salida en formato JSON."),
    allow_primary: bool = typer.Option(
        False,
        "--allow-primary",
        help="Permitir usar la cuenta principal reservada si las alternativas se agotan.",
    ),
) -> None:
    """Ejecución rápida one-shot: genera y descarga un video o imagen en `--output-dir`."""
    out_root = output_dir.expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    kind = media_type.strip().lower()
    if kind == "image":
        req = ImageRequest(
            prompt=prompt,
            output_path=out_root / f"{name}.png",
            aspect_ratio=aspect_ratio,
        )
        _run_image(req, headed=headed, json_output=json_output, allow_primary=allow_primary)
        return
    if kind == "video":
        req_v = VideoRequest(
            prompt=prompt,
            output_path=out_root / f"{name}.mp4",
            aspect_ratio=aspect_ratio,
            video_mode=mode,
        )
        _run_video(req_v, headed=headed, json_output=json_output, allow_primary=allow_primary)
        return
    raise typer.BadParameter("El parámetro --type debe ser 'video' o 'image'.")


def music_command(
    prompt: str = typer.Option(..., "--prompt", "-p", help="Prompt musical para Flow Music."),
    output: Path = typer.Option(..., "--output", "-o", help="Ruta de archivo MP3 salida."),
    instrumental: bool = typer.Option(
        True, "--instrumental/--vocal", help="Generar pista instrumental sin voz."
    ),
    headed: bool = typer.Option(False, "--headed", help="Mostrar ventana del navegador."),
    json_output: bool = typer.Option(False, "--json", help="Salida en formato JSON."),
    allow_primary: bool = typer.Option(
        False,
        "--allow-primary",
        help="Permitir usar la cuenta principal reservada si las alternativas se agotan.",
    ),
) -> None:
    """Genera música en Google Flow Music (flowmusic.app) y la guarda localmente."""
    req = MusicRequest(
        prompt=prompt,
        output_path=output.expanduser().resolve(),
        instrumental=instrumental,
    )
    adapter = PlaywrightFlowAdapter(headless=not headed)
    executor = FlowFailoverExecutor(
        pool_manager=AccountPoolManager(),
        flow_adapter=adapter,
        headless=not headed,
        allow_reserved=allow_primary,
        approval_callback=_make_approval_cb(json_output),
    )
    try:
        is_regen = req.output_path.exists() and req.output_path.stat().st_size > 0
        result: FlowResult = executor.execute(
            lambda session, _acc: session.generate_music(req),
            estimated_credits=0,
            operation_name="music",
            model_name="Flow Music",
            project_name=req.output_path.parent.name,
            is_regeneration=is_regen,
        )
    finally:
        adapter.close_all()

    if json_output:
        typer.echo(json.dumps(result.model_dump(mode="json"), indent=2))
        return
    console.print(
        f"[green]Música generada:[/green] {result.output_path} "
        f"(cuenta: {result.account_id})"
    )

