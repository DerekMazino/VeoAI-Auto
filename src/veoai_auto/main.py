"""Punto de entrada principal del CLI `veoai`."""

from __future__ import annotations

import sys

import typer
from rich.console import Console

from veoai_auto import __version__
from veoai_auto.cli.accounts import accounts_app
from veoai_auto.cli.doctor import doctor_command
from veoai_auto.cli.media import (
    image_command,
    music_command,
    one_shot_command,
    video_command,
)
from veoai_auto.cli.run import run_command
from veoai_auto.cli.thumbnails import thumbnail_command
from veoai_auto.core.errors import VeoAIError

app = typer.Typer(
    name="veoai",
    help="CLI agnóstico para automatización multimedia con Google Flow (Compuertas 1 a 5).",
    no_args_is_help=True,
)
err_console = Console(stderr=True)

app.add_typer(accounts_app, name="accounts")
app.command("doctor")(doctor_command)
app.command("run")(run_command)
app.command("image")(image_command)
app.command("video")(video_command)
app.command("music")(music_command)
app.command("one-shot")(one_shot_command)
app.command("thumbnail")(thumbnail_command)


@app.command("version")
def version_command() -> None:
    """Muestra la versión instalada de veoai-auto."""
    typer.echo(f"veoai-auto {__version__}")


def run() -> None:
    """Ejecuta el CLI traduciendo VeoAIError a códigos de salida estándar (0..4)."""
    try:
        app()
    except VeoAIError as exc:
        err_console.print(f"[red]Error ({int(exc.exit_code)}):[/red] {exc}")
        sys.exit(int(exc.exit_code))


if __name__ == "__main__":
    run()

