"""Comando `doctor` para validación temprana offline de entorno y proyecto."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import List, Optional

import typer
from rich.console import Console
from rich.table import Table

from veoai_auto.accounts.pool import AccountPoolManager
from veoai_auto.core.errors import ExitCode
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.media.audio_engines import find_binary

console = Console()


def _parse_gates(gates_raw: Optional[str]) -> List[int]:
    if not gates_raw or gates_raw.strip().lower() == "all":
        return [1, 2, 3, 4, 5]
    result: List[int] = []
    for part in gates_raw.split(","):
        val = int(part.strip())
        if val < 1 or val > 5:
            raise typer.BadParameter(f"Compuerta inválida: {val}. Debe estar entre 1 y 5.")
        result.append(val)
    return result


def doctor_command(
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
        None, "--gate", "-g", help="Compuertas a validar (ej. '1,2,3' o 'all')."
    ),
    json_output: bool = typer.Option(False, "--json", help="Salida en formato JSON."),
) -> None:
    """Verifica dependencias del sistema, pool de cuentas e insumos del proyecto."""
    has_playwright = importlib.util.find_spec("playwright") is not None
    has_ffmpeg = find_binary("ffmpeg") is not None
    has_ffprobe = find_binary("ffprobe") is not None

    manager = AccountPoolManager()
    accounts = manager.list_accounts()
    total_credits = manager.total_available_credits()

    workspace_errors: List[str] = []
    workspace_checked = any(p is not None for p in (work_dir, input_dir, output_dir, config))
    if workspace_checked:
        paths = WorkspacePaths.resolve(
            work_dir=work_dir,
            input_dir=input_dir,
            output_dir=output_dir,
            config_path=config,
        )
        gates = _parse_gates(gate)
        workspace_errors = paths.validate_gate_inputs(gates)

    report = {
        "python_version": sys.version.split()[0],
        "dependencies": {
            "playwright": has_playwright,
            "ffmpeg": has_ffmpeg,
            "ffprobe": has_ffprobe,
        },
        "accounts": {
            "count": len(accounts),
            "total_active_credits": total_credits,
        },
        "workspace_checked": workspace_checked,
        "workspace_errors": workspace_errors,
    }

    if json_output:
        typer.echo(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        table = Table(title="VeoAI Doctor — Diagnóstico del Entorno")
        table.add_column("Verificación", style="cyan")
        table.add_column("Estado")

        table.add_row("Python", report["python_version"])
        table.add_row(
            "Playwright (Google Flow)",
            "[green]OK[/green]" if has_playwright else "[yellow]No instalado (pip install '.[flow]')[/yellow]",
        )
        table.add_row(
            "ffmpeg / ffprobe (Compuertas 4-5)",
            "[green]OK[/green]" if (has_ffmpeg and has_ffprobe) else "[yellow]Falta en PATH[/yellow]",
        )
        table.add_row(
            "Pool de Cuentas",
            f"{len(accounts)} cuenta(s), {total_credits} créditos activos",
        )
        console.print(table)

        if workspace_checked:
            if workspace_errors:
                for err in workspace_errors:
                    console.print(f"[red]✗ {err}[/red]")
            else:
                console.print("[green]✓ Insumos del workspace válidos para las compuertas solicitadas.[/green]")

    if workspace_errors:
        raise typer.Exit(code=ExitCode.VALIDATION_ERROR)

