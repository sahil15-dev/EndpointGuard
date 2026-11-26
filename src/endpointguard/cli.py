import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from . import __version__, demo
from .checks import apply_drift, run_checks
from .config import ConfigError, Endpoint, load_config
from .drift import load_baseline, save_baseline
from .report import Run, terminal, write_reports

app = typer.Typer(
    help="Check authorized APIs for reliability and contract regressions.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
EndpointOption = Annotated[
    list[str] | None, typer.Option("--endpoint", help="Repeat to select names.")
]
Concurrency = Annotated[int, typer.Option(min=1, max=16, help="Maximum concurrent endpoints.")]
OutputDir = Annotated[Path, typer.Option("--output-dir", "-o", help="Report directory.")]


def config_error(error: ConfigError) -> None:
    Console(stderr=True).print(f"Configuration error: {error}", markup=False, highlight=False)
    raise typer.Exit(2)


def select(config: Path, names: list[str] | None) -> list[Endpoint]:
    configured = load_config(config)
    if not names:
        return configured
    requested = set(names)
    selected = [entry for entry in configured if entry.name in requested]
    if len(selected) != len(requested):
        raise ConfigError("one or more selected endpoint names are absent from the configuration")
    return selected


def emit(run: Run, directory: Path) -> None:
    write_reports(run, directory)
    terminal(run, Console())
    if any(run.failed(result) for result in run.results):
        raise typer.Exit(1)


@app.command()
def run(
    config: Path,
    output_dir: OutputDir = Path("reports"),
    endpoint: EndpointOption = None,
    concurrency: Concurrency = 4,
    baseline: Annotated[
        Path | None, typer.Option(help="Compare against an approved baseline.")
    ] = None,
    fail_on_warning: bool = False,
) -> None:
    """Run API checks and write JSON, JUnit XML, and HTML reports."""
    try:
        entries = select(config, endpoint)
        approved = load_baseline(baseline) if baseline is not None else None
        started = datetime.now(UTC)
        results = asyncio.run(run_checks(entries, concurrency, baseline=approved))
        emit(Run(started, results, fail_on_warning), output_dir)
    except ConfigError as exc:
        config_error(exc)


@app.command()
def baseline(
    config: Path,
    path: Annotated[Path, typer.Option("--output", "-o", help="Baseline file.")],
    endpoint: EndpointOption = None,
    concurrency: Concurrency = 4,
    approve: Annotated[
        bool, typer.Option("--approve", help="Approve replacing the baseline.")
    ] = False,
) -> None:
    """Capture response shapes from passing GET checks."""
    try:
        if path.exists() and not approve:
            raise ConfigError("baseline already exists. Use --approve to replace it")
        entries = select(config, endpoint)
        if any(entry.method != "GET" for entry in entries):
            raise ConfigError("select only GET endpoints for baseline capture")
        results = asyncio.run(run_checks(entries, concurrency))
        if any(
            result.failed or result.name != entry.name or not result.shape.types
            for entry, result in zip(entries, results, strict=True)
        ):
            terminal(Run(datetime.now(UTC), results), Console())
            Console(stderr=True).print("Baseline capture requires passing checks with JSON shapes.")
            raise typer.Exit(1)
        save_baseline(
            path, {result.name: result.shape.encode() for result in results}, approve=approve
        )
        typer.echo("Baseline captured.")
    except ConfigError as exc:
        config_error(exc)


@app.command("demo")
def demo_command(
    output_dir: OutputDir = Path("reports"),
    concurrency: Concurrency = 4,
    fail_on_warning: bool = False,
) -> None:
    """Run intentionally mixed passing and failing checks on localhost."""
    try:
        with demo.server() as (state, origin):
            entries = demo.endpoints(origin)
            captured = asyncio.run(run_checks([entries[-1]], 1, demo_origin=origin))[0]
            if captured.failed or not captured.shape.types:
                raise ConfigError("could not capture the local demo baseline")
            state.changed = True
            started = datetime.now(UTC)
            results = asyncio.run(
                run_checks(
                    entries,
                    concurrency,
                    demo_origin=origin,
                )
            )
            apply_drift(results[-1], {entries[-1].name: captured.shape.encode()}, entries[-1].name)
        emit(Run(started, results, fail_on_warning), output_dir)
    except OSError:
        config_error(ConfigError("could not start the localhost demo"))
    except ConfigError as exc:
        config_error(exc)


@app.command()
def version() -> None:
    """Print the installed version."""
    typer.echo(__version__)


@app.command()
def help(context: typer.Context) -> None:
    """Show command help."""
    if context.parent is not None:
        typer.echo(context.parent.get_help())


def main() -> None:
    app()


if __name__ == "__main__":
    main()
