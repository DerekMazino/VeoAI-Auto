"""Comandos CLI para gestionar el pool de cuentas y créditos de Google Flow."""

from __future__ import annotations

import json
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from veoai_auto.accounts.credit_sync import run_daily_credit_check
from veoai_auto.accounts.history import load_credit_history, summarize_credit_history
from veoai_auto.accounts.pool import AccountPoolManager
from veoai_auto.core.config import DEFAULT_DAILY_ALLOWANCE
from veoai_auto.core.models import AccountPlan, AccountRecord, AccountStatus

accounts_app = typer.Typer(
    name="accounts",
    help="Gestiona cuentas de Google Flow y su recarga diaria de 50 créditos.",
    no_args_is_help=True,
)
console = Console()


@accounts_app.command("add")
def add_account(
    alias: str = typer.Argument(..., help="Alias único de la cuenta (ej. flow_main)."),
    email: str = typer.Option("", "--email", "-e", help="Correo asociado a la cuenta."),
    plan: AccountPlan = typer.Option(
        AccountPlan.FREE, "--plan", help="Plan de la cuenta: free, plus, pro o ultra."
    ),
    daily_allowance: int = typer.Option(
        DEFAULT_DAILY_ALLOWANCE,
        "--daily-allowance",
        help="Créditos gratis diarios (50 por defecto, recarga 24h tras primer uso).",
    ),
    monthly_allowance: int = typer.Option(
        0,
        "--monthly-allowance",
        help="Cupo mensual de pago (ej. 1000 en Pro).",
    ),
    monthly_reset_day: Optional[int] = typer.Option(
        None,
        "--monthly-reset-day",
        min=1,
        max=31,
        help="Día del mes en que recarga la suscripción (ej. 27 en Pro, 9 en Plus).",
    ),
    reserved: bool = typer.Option(
        False,
        "--reserved",
        help="Reserva esta cuenta principalmente para videos largos (requiere aprobación en Shorts).",
    ),
    priority: int = typer.Option(
        1,
        "--priority",
        "-p",
        help="Prioridad de consumo (menor número = se usa primero en drain_first).",
    ),
    login: bool = typer.Option(
        False,
        "--login",
        help="Abre el navegador inmediatamente para iniciar sesión en Google Flow.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Salida en formato JSON."),
) -> None:
    """Registra una cuenta en el pool y crea su directorio de perfil persistente."""
    manager = AccountPoolManager()
    record = manager.add_account(
        account_id=alias,
        email=email,
        plan=plan,
        daily_allowance=daily_allowance,
        monthly_allowance=monthly_allowance,
        monthly_reset_day=monthly_reset_day,
        reserved_for_long_form=reserved,
        priority=priority,
    )
    if login:
        from veoai_auto.flow.playwright_flow import PlaywrightFlowAdapter

        PlaywrightFlowAdapter(headless=False).interactive_login(record)
    if json_output:
        typer.echo(json.dumps(record.model_dump(mode="json"), indent=2))
        return

    console.print(
        f"[green]Cuenta '{record.account_id}' registrada.[/green] "
        f"Créditos: {record.credits_remaining}/{record.daily_allowance} | "
        f"Perfil: {record.profile_dir}"
    )


def render_accounts_table(
    target_console: Console,
    accounts: list[AccountRecord],
    manager: AccountPoolManager,
    title: str = "Pool de Cuentas Google Flow",
) -> None:
    """Imprime la tabla resumen del pool de cuentas y el total de créditos activos."""
    if not accounts:
        target_console.print("[yellow]No hay cuentas registradas en el pool.[/yellow]")
        return

    table = Table(title=title)
    table.add_column("Alias", style="cyan", no_wrap=True)
    table.add_column("Email")
    table.add_column("Plan")
    table.add_column("Estado")
    table.add_column("Créditos", justify="right")
    table.add_column("Prioridad", justify="right")
    table.add_column("Última Sinc. (UTC)")

    for acc in accounts:
        synced_str = (
            acc.last_synced_at.strftime("%Y-%m-%d %H:%M")
            if acc.last_synced_at
            else "nunca"
        )
        plan_label = f"{acc.plan.value} (reservada)" if acc.reserved_for_long_form else acc.plan.value
        table.add_row(
            acc.account_id,
            acc.email or "-",
            plan_label,
            acc.status.value,
            str(acc.credits_remaining),
            str(acc.priority),
            synced_str,
        )
    target_console.print(table)
    target_console.print(
        f"Total créditos activos disponibles: [bold]{manager.total_available_credits()}[/bold]"
    )


@accounts_app.command("list")
def list_accounts(
    json_output: bool = typer.Option(False, "--json", help="Salida en formato JSON."),
) -> None:
    """Lista las cuentas del pool aplicando el reset diario (00:00 UTC) si corresponde."""
    manager = AccountPoolManager()
    accounts = manager.list_accounts()

    if json_output:
        payload = [a.model_dump(mode="json") for a in accounts]
        typer.echo(json.dumps(payload, indent=2))
        return

    render_accounts_table(console, accounts, manager)


@accounts_app.command("config")
def configure_account_cmd(
    alias: str = typer.Argument(..., help="Alias de la cuenta a configurar."),
    plan: Optional[AccountPlan] = typer.Option(None, "--plan", help="free, plus, pro o ultra."),
    reserved: Optional[bool] = typer.Option(
        None, "--reserved/--no-reserved", help="Reservar para videos largos."
    ),
    daily_allowance: Optional[int] = typer.Option(None, "--daily-allowance", help="Cupo diario gratis."),
    monthly_allowance: Optional[int] = typer.Option(None, "--monthly-allowance", help="Cupo mensual de pago."),
    monthly_reset_day: Optional[int] = typer.Option(
        None, "--monthly-reset-day", min=1, max=31, help="Día del mes de recarga mensual."
    ),
    priority: Optional[int] = typer.Option(None, "--priority", help="Prioridad de consumo."),
    json_output: bool = typer.Option(False, "--json", help="Salida en formato JSON."),
) -> None:
    """Actualiza el plan, reserva o ciclos de recarga de una cuenta existente."""
    manager = AccountPoolManager()
    updated = manager.configure_account(
        account_id=alias,
        plan=plan,
        reserved_for_long_form=reserved,
        daily_allowance=daily_allowance,
        monthly_allowance=monthly_allowance,
        monthly_reset_day=monthly_reset_day,
        priority=priority,
    )
    if json_output:
        typer.echo(json.dumps(updated.model_dump(mode="json"), indent=2))
        return
    console.print(
        f"[green]Cuenta '{updated.account_id}' actualizada:[/green] "
        f"plan={updated.plan.value}, reservada={updated.reserved_for_long_form}, "
        f"mensual={updated.monthly_allowance} (día {updated.monthly_reset_day}), "
        f"prioridad={updated.priority}"
    )


@accounts_app.command("enable")
def enable_account(alias: str = typer.Argument(..., help="Alias de la cuenta.")) -> None:
    """Habilita una cuenta previamente deshabilitada o pendiente de auth."""
    manager = AccountPoolManager()
    record = manager.set_status(alias, AccountStatus.ACTIVE)
    console.print(f"[green]Cuenta '{record.account_id}' habilitada (ACTIVE).[/green]")


@accounts_app.command("disable")
def disable_account(alias: str = typer.Argument(..., help="Alias de la cuenta.")) -> None:
    """Deshabilita temporalmente una cuenta del pool."""
    manager = AccountPoolManager()
    record = manager.set_status(alias, AccountStatus.DISABLED)
    console.print(f"[yellow]Cuenta '{record.account_id}' deshabilitada (DISABLED).[/yellow]")


@accounts_app.command("remove")
def remove_account(
    alias: str = typer.Argument(..., help="Alias de la cuenta a eliminar."),
    delete_profile: bool = typer.Option(
        False, "--delete-profile", help="Elimina también el perfil de navegador local."
    ),
) -> None:
    """Elimina una cuenta del pool."""
    manager = AccountPoolManager()
    manager.remove_account(alias, delete_profile=delete_profile)
    console.print(f"[green]Cuenta '{alias}' eliminada del pool.[/green]")


@accounts_app.command("auth")
def auth_account(
    alias: str = typer.Argument(..., help="Alias de la cuenta a autenticar."),
    music: bool = typer.Option(
        False, "--music", help="Abre Flow Music (flowmusic.app) para iniciar sesión."
    ),
) -> None:
    """Abre el navegador para iniciar o renovar sesión en Google Flow y marca ACTIVE."""
    from veoai_auto.flow.playwright_flow import PlaywrightFlowAdapter
    from veoai_auto.flow.selectors import FLOW_HOME_URL, FLOW_MUSIC_URL

    manager = AccountPoolManager()
    accounts = manager.list_accounts()
    target = next((a for a in accounts if a.account_id == alias), None)
    if target is None:
        raise typer.BadParameter(f"Cuenta no encontrada: '{alias}'.")

    url = FLOW_MUSIC_URL if music else FLOW_HOME_URL
    PlaywrightFlowAdapter(headless=False).interactive_login(target, target_url=url)
    manager.set_status(alias, AccountStatus.ACTIVE)
    console.print(f"[green]Sesión guardada y cuenta '{alias}' marcada como ACTIVE.[/green]")


@accounts_app.command("sync")
def sync_accounts(
    alias: Optional[str] = typer.Option(
        None, "--alias", "-a", help="Alias específico a sincronizar."
    ),
    live: bool = typer.Option(
        False, "--live", help="Consulta el saldo real en Google Flow vía Playwright."
    ),
    headed: bool = typer.Option(
        False, "--headed", help="Muestra el navegador durante la consulta en vivo."
    ),
    json_output: bool = typer.Option(False, "--json", help="Salida en formato JSON."),
) -> None:
    """Aplica el ciclo diario y opcionalmente sincroniza el saldo real en Google Flow."""
    manager = AccountPoolManager()

    if live:
        progress_cb = None if json_output else (lambda msg: console.print(f"[dim]{msg}[/dim]"))
        result = run_daily_credit_check(
            manager,
            force=True,
            alias=alias,
            headless=not headed,
            on_progress=progress_cb,
        )
        accounts = manager.list_accounts()
        if alias:
            accounts = [a for a in accounts if a.account_id == alias]
        if json_output:
            typer.echo(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
            return
        for outcome in result.outcomes:
            if outcome.error:
                console.print(f"[yellow]⚠ {outcome.account_id}:[/yellow] {outcome.error}")
        render_accounts_table(
            console, accounts, manager, title="Pool de Cuentas Google Flow (Sincronizado)"
        )
        return

    accounts = manager.list_accounts()
    if alias:
        accounts = [a for a in accounts if a.account_id == alias]

    if json_output:
        typer.echo(json.dumps([a.model_dump(mode="json") for a in accounts], indent=2))
        return
    console.print(
        f"[green]Sincronización completada.[/green] "
        f"Cuentas evaluadas: {len(accounts)} | "
        f"Créditos activos totales: {manager.total_available_credits()}"
    )


@accounts_app.command("check-credits")
def check_credits(
    alias: Optional[str] = typer.Option(
        None, "--alias", "-a", help="Validar solo una cuenta específica."
    ),
    force: bool = typer.Option(
        True,
        "--force/--if-needed",
        help="Ejecuta siempre (--force, por defecto) o solo si hoy aún no se ha validado (--if-needed).",
    ),
    headed: bool = typer.Option(
        False, "--headed", help="Muestra la ventana del navegador durante la consulta."
    ),
    json_output: bool = typer.Option(False, "--json", help="Salida en formato JSON."),
) -> None:
    """Valida en vivo los créditos reales de las cuentas del pool en Google Flow."""
    manager = AccountPoolManager()
    progress_cb = None if json_output else (lambda msg: console.print(f"[dim]{msg}[/dim]"))
    result = run_daily_credit_check(
        manager,
        force=force,
        alias=alias,
        headless=not headed,
        on_progress=progress_cb,
    )

    if json_output:
        typer.echo(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        return

    if not result.executed:
        console.print(
            f"[cyan]La validación diaria de créditos ya se ejecutó hoy ({result.check_date}).[/cyan] "
            "Usa --force para volver a consultarla."
        )
        render_accounts_table(console, manager.list_accounts(), manager)
        return

    for outcome in result.outcomes:
        if outcome.error:
            console.print(f"[yellow]⚠ {outcome.account_id}:[/yellow] {outcome.error}")

    accounts = manager.list_accounts()
    if alias:
        accounts = [a for a in accounts if a.account_id == alias]
    render_accounts_table(
        console,
        accounts,
        manager,
        title=f"Validación de Créditos Google Flow ({result.check_date})",
    )


@accounts_app.command("report")
def report_credits(
    account: Optional[str] = typer.Option(
        None, "--account", "-a", help="Filtrar por alias de cuenta."
    ),
    project: Optional[str] = typer.Option(
        None, "--project", "-p", help="Filtrar por nombre de proyecto."
    ),
    json_output: bool = typer.Option(False, "--json", help="Salida en formato JSON."),
) -> None:
    """Muestra reporte de consumo real, promedios y regeneraciones."""
    entries = load_credit_history(account_id=account, project=project)
    summary = summarize_credit_history(entries)

    if json_output:
        typer.echo(json.dumps(summary, indent=2, ensure_ascii=False))
        return

    table = Table(title="Reporte de Consumo de Créditos Google Flow")
    table.add_column("Métrica", style="cyan")
    table.add_column("Valor", justify="right")
    table.add_row("Solicitudes registradas", str(summary["total_requests"]))
    table.add_row("Total créditos gastados", str(summary["total_credits_spent"]))
    table.add_row("Promedio por solicitud", str(summary["average_per_request"]))
    table.add_row("Regeneraciones", str(summary["regenerations"]))
    console.print(table)

