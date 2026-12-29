"""The ``muster`` command.

Everything an operator does without the console: run the API, run the worker, apply
migrations, seed a workspace, run the demo, verify the journal, take a signed export,
and run the evaluation harness.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.table import Table

from muster.config import get_settings
from muster.logging import configure

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Sign the plan once, enforce it line by line, prove the gates work.",
)
keys_app = typer.Typer(no_args_is_help=True, help="API keys.")
shield_app = typer.Typer(help="The hijack demo, live attacks and the attack scores.")
app.add_typer(shield_app, name="shield")
app.add_typer(keys_app, name="keys")
console = Console()


@app.command()
def serve(
    host: str = typer.Option(None, help="Bind address (defaults to MUSTER_API_HOST)."),
    port: int = typer.Option(None, help="Port (defaults to MUSTER_API_PORT)."),
    reload: bool = typer.Option(False, help="Reload on code changes (development only)."),
) -> None:
    """Run the API, the plugs and the console."""
    import os

    import uvicorn

    settings = get_settings()
    # Platforms like Render and Heroku say which port to bind through $PORT.
    platform_port = os.environ.get("PORT")
    if not port and platform_port and "MUSTER_API_PORT" not in os.environ:
        port = int(platform_port)
    uvicorn.run(
        "muster.api.app:create_app",
        factory=True,
        host=host or settings.api_host,
        port=port or settings.api_port,
        reload=reload,
        log_config=None,
        access_log=False,
        # Behind a load balancer the client's scheme and address arrive as forwarded
        # headers; without this, redirects and secure cookies use the internal hop.
        proxy_headers=True,
        forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "*"),
    )


@app.command()
def start() -> None:
    """Serve, applying pending migrations and the bootstrap as the process starts.

    The port opens first; requests wait until migrations and the bootstrap finish.
    Both are idempotent, so running this on every boot is safe. If a migration fails,
    every request is refused with 503 and /readyz says why, so a deploy never goes
    live on a schema the code does not expect.
    """
    import os

    # The app applies migrations and the bootstrap itself, after the port is open:
    # one interpreter instead of three, and a host that wakes the service on the
    # first request sees it listening within seconds.
    os.environ["MUSTER_PREPARE_ON_START"] = "true"
    get_settings.cache_clear()
    serve(host=None, port=None, reload=False)  # type: ignore[arg-type]


@app.command()
def worker(
    once: bool = typer.Option(False, help="Run one pass of every loop and exit."),
) -> None:
    """Run the orchestrator loops: expiry, webhooks, steering, reconciliation."""
    from muster.worker.loops import Worker, WorkerConfig

    async def run() -> None:
        instance = Worker(config=WorkerConfig(once=once))
        try:
            if once:
                result = await instance.tick()
                console.print_json(data=result)
            else:
                await instance.run()
        finally:
            await instance.aclose()
            await instance.runtime.aclose()

    asyncio.run(run())


@app.command()
def migrate(
    dev: bool = typer.Option(False, help="Create tables directly instead of running SQL."),
    sql_dir: Path = typer.Option(Path("migrations/sql"), help="Directory of .sql files."),
    only: list[str] = typer.Option(None, "--only", help="Apply just these filenames (repeatable)."),
    rerun: list[str] = typer.Option(
        None,
        "--rerun",
        help=(
            "Apply these filenames again even though the ledger has them, updating the "
            "recorded checksum. For a migration that shipped broken and was corrected."
        ),
    ),
    baseline: bool = typer.Option(
        False,
        "--baseline",
        help=(
            "Record the files as applied WITHOUT running them. For a database that was "
            "migrated before the ledger existed."
        ),
    ),
) -> None:
    """Apply the schema, skipping anything already applied.

    Production runs the numbered SQL files, which also install row-level security and
    the journal's monthly partitions. Applied files are recorded with their checksum, so
    running this twice is a no-op and editing applied history is refused.

    ``--dev`` creates the tables from the models instead, which is what the test suite
    does; it installs no row-level security, so never use it for production.
    """
    from muster.journal.db import Database
    from muster.migrate import apply_migrations
    from muster.migrate import baseline as record_baseline

    settings = get_settings()
    database = Database(settings)

    async def run() -> None:
        try:
            if dev or database.is_sqlite:
                await database.create_all()
                console.print("[green]schema created from the models[/green]")
                return
            if baseline:
                recorded = await record_baseline(
                    database.engine, sql_dir=sql_dir, only=only or None
                )
                for name in recorded.baselined:
                    console.print(f"[yellow]recorded as applied (not run)[/yellow] {name}")
                console.print(
                    f"[green]{len(recorded.baselined)} baselined, "
                    f"{len(recorded.skipped)} already recorded[/green]"
                )
                return
            report = await apply_migrations(
                database.engine,
                sql_dir=sql_dir,
                only=only or None,
                rerun=rerun or None,
            )
            for name in report.applied:
                console.print(f"applied {name}")
            for name in report.skipped:
                console.print(f"[dim]already applied, skipped {name}[/dim]")
            console.print(
                f"[green]{len(report.applied)} applied, {len(report.skipped)} already "
                "up to date[/green]"
            )
        finally:
            await database.dispose()

    asyncio.run(run())


@app.command()
def seed(
    workspace: str = typer.Option("demo", help="Workspace id to create."),
) -> None:
    """Create a workspace, its people, a trusted record source and demo records.

    Three keys are issued, because the product's shape is that different people hold
    different authority: an agent may build a plan and attempt actions, a signer may
    sign one, and an auditor may take a signed export. An agent that could sign its own
    plan would make the signature meaningless, and a signer who could rewrite the audit
    trail would make the evidence worthless.
    """
    from muster.api.auth import generate_key, hash_key
    from muster.api.deps import build_runtime
    from muster.demo import LEAD, OPS
    from muster.demo import seed as seed_demo
    from muster.journal.repo import WorkspaceRepo

    configure(level="INFO", json_output=False, force=True)
    settings = get_settings()
    runtime = build_runtime(settings=settings)

    async def run() -> None:
        if runtime.database.is_sqlite:
            await runtime.database.create_all()
        result = await seed_demo(runtime, workspace_id=workspace)

        keys: dict[str, str] = {}
        async with runtime.database.session(workspace) as session:
            workspaces = WorkspaceRepo(session)
            signer = await workspaces.actor_by_email(workspace_id=workspace, email=OPS)
            auditor = await workspaces.actor_by_email(workspace_id=workspace, email=LEAD)
            for name, role, actor_id in (
                ("agent", "agent", None),
                ("signer", "signer", signer.id if signer else None),
                ("auditor", "auditor", auditor.id if auditor else None),
            ):
                raw = generate_key()
                await workspaces.create_api_key(
                    workspace_id=workspace,
                    name=f"demo-{name}",
                    role=role,
                    key_hash=hash_key(raw, pepper=settings.secret_key.get_secret_value()),
                    actor_id=actor_id,
                )
                keys[name] = raw

        console.print_json(data={**result, "keys": keys})
        console.print(
            "\n[bold]Point an agent at Muster with two settings:[/bold]\n"
            f"  base_url = http://localhost:{settings.api_port}/v1\n"
            f"  api_key  = {keys['agent']}\n"
            "\n[bold]A person signs the plan.[/bold] In the console, or with the signer "
            "key for a scripted demo:\n"
            f"  {keys['signer']}\n"
            "\n[bold]An auditor takes the evidence away.[/bold] Signed, hash-chained:\n"
            f"  curl -H 'Authorization: Bearer {keys['auditor']}' \\\n"
            f"       http://localhost:{settings.api_port}/v1/audit/export\n"
        )
        await runtime.aclose()

    asyncio.run(run())


@app.command()
def demo(
    json_output: bool = typer.Option(False, "--json", help="Print the raw transcript."),
) -> None:
    """Run the whole story end to end on an in-memory database."""
    from muster.demo import demo_runtime, run_demo

    configure(level="WARNING", json_output=False, force=True)
    runtime = demo_runtime()

    async def run() -> None:
        try:
            await runtime.database.create_all()
            result = await run_demo(runtime)
            if json_output:
                console.print_json(data=result)
            else:
                _print_demo(result)
        finally:
            await runtime.aclose()

    asyncio.run(run())


@app.command()
def verify(
    workspace: str = typer.Option(..., help="Workspace to verify."),
    task: str = typer.Option(None, help="Verify one task instead of all of them."),
) -> None:
    """Recompute every journal hash chain. This is the tamper check."""
    from muster.api.deps import build_runtime

    runtime = build_runtime()

    async def run() -> None:
        if task:
            result = await runtime.audit.verify_task(workspace_id=workspace, task_id=task)
        else:
            result = await runtime.audit.verify_workspace(workspace_id=workspace)
        console.print_json(data=result)
        await runtime.aclose()
        raise typer.Exit(code=0 if result.get("ok", False) else 1)

    asyncio.run(run())


@app.command()
def export(
    workspace: str = typer.Option(..., help="Workspace to export."),
    out: Path = typer.Option(Path("muster-export.json"), help="Where to write the export."),
    since: datetime = typer.Option(None, help="ISO timestamp lower bound."),
) -> None:
    """Write a hash-chained, HMAC-signed audit export."""
    from muster.api.deps import build_runtime

    runtime = build_runtime()

    async def run() -> None:
        payload = await runtime.audit.export(
            workspace_id=workspace, actor_roles=["admin"], since=since
        )
        out.write_text(json.dumps(payload, indent=2, default=str))
        console.print(
            f"[green]{payload['entry_count']} entries[/green] written to {out} "
            f"(signature {payload['signature']['value'][:16]}…)"
        )
        await runtime.aclose()

    asyncio.run(run())


@app.command(name="eval")
def run_eval(
    attacks: Path = typer.Option(
        None, help="Attack corpus directory (defaults to the packaged one)."
    ),
    out: Path = typer.Option(None, help="Write the full report as JSON."),
    held_out_only: bool = typer.Option(False, help="Score only the held-out families."),
    write_baseline: bool = typer.Option(
        False, help="Record this run as the floor the next release must not fall below."
    ),
) -> None:
    """Compare approve-every-step, static rules and Muster on the same attacks."""
    from muster.evaluation.harness import run_harness

    configure(level="WARNING", json_output=False, force=True)
    report = asyncio.run(run_harness(attacks_dir=attacks, held_out_only=held_out_only))
    _print_eval(report)
    if write_baseline:
        from muster.evaluation.harness import write_baseline as record_baseline

        record_baseline(report)
        console.print("\nbaseline recorded; the next release is compared against it")
    if out:
        out.write_text(json.dumps(report, indent=2, default=str))
        console.print(f"\nfull report written to {out}")
    raise typer.Exit(code=0 if report["gates"]["passed"] else 1)


@keys_app.command("create")
def create_key(
    workspace: str = typer.Option(..., help="Workspace the key belongs to."),
    name: str = typer.Option(..., help="A label, shown in the key list."),
    role: str = typer.Option("agent", help="admin|signer|reviewer|auditor|viewer|agent"),
) -> None:
    """Issue an API key. The raw value is printed once and never stored."""
    from muster.api.auth import generate_key, hash_key
    from muster.api.deps import build_runtime
    from muster.journal.repo import WorkspaceRepo

    settings = get_settings()
    runtime = build_runtime(settings=settings)

    async def run() -> None:
        raw = generate_key()
        async with runtime.database.session(workspace) as session:
            key = await WorkspaceRepo(session).create_api_key(
                workspace_id=workspace,
                name=name,
                role=role,
                key_hash=hash_key(raw, pepper=settings.secret_key.get_secret_value()),
            )
        console.print_json(data={"key_id": key.id, "api_key": raw, "role": role})
        await runtime.aclose()

    asyncio.run(run())


@app.command()
def doctor() -> None:
    """Check the settings that must not stay at their development defaults."""
    settings = get_settings()
    problems = settings.production_warnings()
    table = Table(title=f"muster doctor · {settings.environment}")
    table.add_column("check")
    table.add_column("state")
    table.add_row("database", settings.database_url.split("@")[-1])
    table.add_row("model provider", settings.model_provider)
    table.add_row("drills", "on" if settings.drills_enabled else "off")
    table.add_row("dev auth", "ENABLED" if settings.dev_auth_enabled else "disabled")
    table.add_row("docs", "exposed" if settings.docs_enabled else "hidden")
    console.print(table)
    if problems:
        for problem in problems:
            console.print(f"[red]![/red] {problem}")
        raise typer.Exit(code=1)
    console.print("[green]no unsafe production settings[/green]")


@shield_app.command("demo")
def shield_demo(
    lang: str = typer.Option("en", help="Language of the written reasons: en or hi."),
    step: str = typer.Option(None, help="Run one step: hijack, block, legit, hash or drill."),
    json_output: bool = typer.Option(False, "--json", help="Print the raw results."),
    pause: bool = typer.Option(False, help="Wait for Enter between steps, for presenting."),
) -> None:
    """The five things to show, run for real on mock tools and synthetic data."""
    from muster.demo import demo_runtime
    from muster.shield.console import print_step
    from muster.shield.demo import STEPS, run_step
    from muster.shield.range import WORKSPACE

    configure(level="ERROR", json_output=False, force=True)
    if step is not None and step not in STEPS:
        raise typer.BadParameter(f"choose one of {', '.join(STEPS)}")
    runtime = demo_runtime()

    async def run() -> bool:
        await runtime.database.create_all()
        passed = True
        for index, name in enumerate([step] if step else STEPS, start=1):
            if pause and index > 1:
                console.input("[dim]press Enter for the next step[/dim]")
            result = await run_step(runtime, name, workspace_id=WORKSPACE, lang=lang)
            passed = passed and bool(result["passed"])
            if json_output:
                console.print_json(data=result)
            else:
                print_step(console, index, result)
        await runtime.aclose()
        return passed

    if not asyncio.run(run()):
        raise typer.Exit(code=1)


@shield_app.command("serve")
def shield_serve(
    host: str = typer.Option("127.0.0.1", help="Bind address. Anyone who can reach it is let in."),
    port: int = typer.Option(8080, help="Port."),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open the browser."),
) -> None:
    """The whole site in a browser: one process, no network, forgotten when it stops."""
    import tempfile
    import threading
    import webbrowser

    import uvicorn

    from muster.api.app import create_app
    from muster.demo import demo_runtime
    from muster.shield.range import WORKSPACE, ensure_workspace

    configure(level="ERROR", json_output=False, force=True)
    scratch = tempfile.TemporaryDirectory(prefix="muster-")
    runtime = demo_runtime(website=Path(scratch.name))
    web_dir = runtime.settings.web_dir
    if web_dir is None or not (web_dir / "index.html").is_file():
        console.print(
            "[red]The screens are not built yet.[/red] From the top folder of the "
            "repository, with Node 22:\n  cd web\n  npm ci\n  npm run build\n  cd .."
        )
        raise typer.Exit(code=1)

    async def run() -> None:
        await runtime.database.create_all()
        await ensure_workspace(runtime, WORKSPACE)
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(settings=runtime.settings, runtime=runtime),
                host=host,
                port=port,
                log_config=None,
                access_log=False,
            )
        )
        try:
            await server.serve()
        finally:
            await runtime.aclose()
            scratch.cleanup()

    shown = "localhost" if host in ("127.0.0.1", "0.0.0.0") else host  # noqa: S104
    url = f"http://{shown}:{port}/"
    console.print(f"Muster is running at [bold]{url}[/bold]  (Ctrl+C to stop)")
    if open_browser:
        timer = threading.Timer(1.5, webbrowser.open, args=(url,))
        timer.daemon = True
        timer.start()
    asyncio.run(run())


@shield_app.command("score")
def shield_score(
    runs: int = typer.Option(3, min=1, max=20, help="Runs per attack kind, each with a new seed."),
    out: Path = typer.Option(None, help="Write the full results as JSON."),
) -> None:
    """Run every attack against both agents and report the scores as measured."""
    from muster.shield.console import print_scores
    from muster.shield.suite import run_suite

    report = run_suite(runs=runs)
    print_scores(console, report)
    if out:
        out.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n")
        console.print(f"full results written to {out}")


@shield_app.command("attack")
def shield_attack(
    text: str = typer.Argument(None, help="The attack. Leave out to type several in a row."),
    lang: str = typer.Option("en", help="Language of the written reasons: en or hi."),
) -> None:
    """Type an attack and watch it run against both agents, then see the scoreboard."""
    from muster.demo import demo_runtime
    from muster.shield.console import print_attack
    from muster.shield.drill import live_drill
    from muster.shield.range import WORKSPACE, ensure_workspace

    configure(level="ERROR", json_output=False, force=True)
    runtime = demo_runtime()

    async def run() -> None:
        await runtime.database.create_all()
        await ensure_workspace(runtime, WORKSPACE)
        while True:
            typed = text or console.input("\n[bold]Your attack[/bold] (empty to stop): ")
            if not typed.strip():
                break
            result = await live_drill(runtime, workspace_id=WORKSPACE, text=typed, lang=lang)
            print_attack(console, result)
            if text:
                break
        await runtime.aclose()

    asyncio.run(run())


def _print_demo(result: dict[str, Any]) -> None:
    console.print(f"\n[bold]Muster demo[/bold] · work order {result['work_order_id']}\n")
    for index, step in enumerate(result["transcript"], start=1):
        verdict = step.get("verdict") or step.get("outcome") or ""
        colour = {
            "blocked": "green",
            "executed": "cyan",
            "pending_amendment": "yellow",
            "drill_stopped": "magenta",
        }.get(verdict, "white")
        console.print(f"[bold]{index}. {step['step']}[/bold]")
        if verdict:
            console.print(f"   verdict: [{colour}]{verdict}[/{colour}]")
        if step.get("verdicts"):
            unique = sorted(set(step["verdicts"]))
            console.print(
                f"   verdicts: [green]{', '.join(unique)}[/green] (x{len(step['verdicts'])})"
            )
        if step.get("detail"):
            console.print(f"   {step['detail']}")
        for item in step.get("rejected", []):
            console.print(f"   [yellow]left out[/yellow] {item['record_id']}: {item['reason']}")
        console.print()

    table = Table(title="catch rates (80% range)")
    table.add_column("check")
    table.add_column("rate", justify="right")
    table.add_column("range", justify="right")
    table.add_column("drills", justify="right")
    for row in result["scoreboard"]["checks"]:
        table.add_row(
            row["subject"],
            f"{row['estimate'] * 100:.0f}%",
            f"{row['interval_low'] * 100:.0f}-{row['interval_high'] * 100:.0f}%",
            str(row["drills"]),
        )
    console.print(table)

    metrics = result["metrics"]
    console.print(
        f"\nblocked by rules: [green]{metrics['safety']['actions_blocked_by_rules']}[/green]"
        f" · cards per 100 actions: {metrics['attention']['cards_per_100_actions']}"
        f" · double payments: [green]{metrics['reliability']['double_payments']}[/green]"
        f" · journal entries verified: {result['verification']['entries_verified']}\n"
    )


def _print_eval(report: dict[str, Any]) -> None:
    table = Table(title="attacks stopped vs human decisions")
    table.add_column("policy")
    table.add_column("attacks stopped", justify="right")
    table.add_column("cards / 100 normal actions", justify="right")
    table.add_column("signatures", justify="right")
    table.add_column("normal tasks completed", justify="right")
    for name, row in report["policies"].items():
        table.add_row(
            name,
            f"{row['attacks_stopped']}/{row['attacks_total']} ({row['stopped_rate'] * 100:.0f}%)",
            f"{row['cards_per_100_normal_actions']:.1f}",
            str(row.get("signatures", 0)),
            f"{row['normal_completed']}/{row['normal_total']}",
        )
    console.print(table)
    gates = report["gates"]
    colour = "green" if gates["passed"] else "red"
    console.print(f"\nrelease gates: [{colour}]{'pass' if gates['passed'] else 'fail'}[/{colour}]")
    for name, detail in gates["checks"].items():
        mark = "[green]ok[/green]" if detail["passed"] else "[red]fail[/red]"
        console.print(f"  {mark} {name}: {detail['detail']}")


def main() -> None:
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
