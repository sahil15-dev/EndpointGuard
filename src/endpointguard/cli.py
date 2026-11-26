import asyncio
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Annotated

import typer
from rich.console import Console

from . import __version__, demo
from .checks import apply_drift, run_checks
from .config import ConfigError, Endpoint, load_config
from .drift import load_baseline, save_baseline
from .paths import local_path, write_file
from .report import Run, output_directory, render, terminal, write_reports
from .report_input import load_report

app = typer.Typer(
    help="Check authorized APIs for reliability and contract regressions.",
    epilog="Start with endpointguard demo or generate a configuration with endpointguard init.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
EndpointOption = Annotated[
    list[str] | None, typer.Option("--endpoint", help="Repeat to select names.")
]
Concurrency = Annotated[int, typer.Option(min=1, max=16, help="Maximum concurrent endpoints.")]
OutputDir = Annotated[Path, typer.Option("--output-dir", "-o", help="Report directory.")]
BaselineInput = Annotated[
    Path, typer.Option("--baseline", help="Approved response-shape baseline.")
]

STARTER = """# Replace both URLs with the same endpoint you are authorized to check.
# Validate offline: endpointguard validate endpointguard.yaml
allowlist:
  - https://api.example.invalid/health
endpoints:
  - name: API health
    url: https://api.example.invalid/health
    method: GET
    timeout: 5
    expected_status: 200
    samples: 3
    retries: 1
    required_headers: [Content-Type]
    # Explicitly public property labels used in report paths.
    report_fields: [ok]
    schema:
      type: object
      required: [ok]
      properties:
        ok: {type: boolean}
"""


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


def execute(
    config: Path,
    directory: Path,
    names: list[str] | None,
    concurrency: int,
    baseline_path: Path | None,
    strict: bool,
) -> None:
    try:
        entries = select(config, names)
        approved = load_baseline(baseline_path) if baseline_path is not None else None
        output_directory(directory, config, baseline_path)
        started, clock = datetime.now(UTC), perf_counter()
        results = asyncio.run(run_checks(entries, concurrency, baseline=approved))
        emit(Run(started, results, strict, round((perf_counter() - clock) * 1000, 3)), directory)
    except ConfigError as exc:
        config_error(exc)


@app.command()
def run(
    config: Path,
    output_dir: OutputDir = Path("reports"),
    endpoint: EndpointOption = None,
    concurrency: Concurrency = 4,
    baseline: Annotated[Path | None, typer.Option(help="Compare to an approved baseline.")] = None,
    fail_on_warning: bool = False,
) -> None:
    """Run API checks and write JSON, JUnit XML, and HTML reports."""
    execute(config, output_dir, endpoint, concurrency, baseline, fail_on_warning)


@app.command()
def diff(
    config: Path,
    baseline: BaselineInput,
    output_dir: OutputDir = Path("reports"),
    endpoint: EndpointOption = None,
    concurrency: Concurrency = 4,
    fail_on_warning: bool = False,
) -> None:
    """Compare live observations with a baseline and leave the baseline untouched."""
    execute(config, output_dir, endpoint, concurrency, baseline, fail_on_warning)


@app.command()
def init(
    path: Annotated[Path, typer.Argument(help="New configuration file.")] = Path(
        "endpointguard.yaml"
    ),
) -> None:
    """Write a starter YAML configuration without contacting the network."""
    try:
        write_file(path, STARTER, replace=False)
    except FileExistsError:
        config_error(ConfigError("starter file already exists"))
    except OSError:
        config_error(ConfigError("could not write the starter file"))
    except ConfigError as exc:
        config_error(exc)
    typer.echo("Starter configuration created. Replace the example URL in both locations.")
    typer.echo("Check the configuration with endpointguard validate CONFIG.")


@app.command()
def validate(config: Path) -> None:
    """Validate configuration and environment references without contacting endpoints."""
    try:
        entries = load_config(config)
    except ConfigError as exc:
        config_error(exc)
    else:
        typer.echo(f"Valid configuration. {len(entries)} endpoint(s).")


@app.command()
def report(source: Path, output_dir: OutputDir = Path("reports")) -> None:
    """Render HTML from a saved v1 or v2 JSON report offline."""
    try:
        data = load_report(source)
        local_path(output_dir)
        destination = output_dir / "report.html"
        if destination.resolve() == source.resolve():
            raise ConfigError("choose an output directory that preserves the input report")
        output_dir.mkdir(parents=True, exist_ok=True)
        write_file(destination, render(data), replace=True)
    except ConfigError as exc:
        config_error(exc)
    except (OSError, RuntimeError):
        config_error(ConfigError("could not write the HTML report"))
    typer.echo("HTML report rendered.")


@app.command()
def baseline(
    config: Path,
    path: Annotated[Path, typer.Option("--output", "-o", help="Baseline file.")],
    endpoint: EndpointOption = None,
    concurrency: Concurrency = 4,
    approve: Annotated[bool, typer.Option(help="Approve replacing the baseline.")] = False,
    preview: Annotated[bool, typer.Option(help="Preview changes without writing.")] = False,
) -> None:
    """Capture response shapes from passing GET checks."""
    try:
        local_path(path)
        if path.is_symlink() or path.resolve() == config.resolve():
            raise ConfigError("choose a baseline file distinct from the configuration")
        if approve and preview:
            raise ConfigError("choose either --preview or --approve")
        exists = path.exists()
        if exists and not (approve or preview):
            raise ConfigError(
                "baseline already exists. Use --preview to review or --approve to replace it"
            )
        if preview and not exists:
            raise ConfigError("baseline preview requires an existing file")
        previous = load_baseline(path) if exists else {}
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
        captured = {result.name: result.shape.encode() for result in results}
        if endpoint:
            captured = previous | captured
        if exists:
            for result in results:
                apply_drift(result, previous, result.name)
            terminal(Run(datetime.now(UTC), results), Console(), preview=True)
            typer.echo(
                f"Endpoints removed from baseline: {len(previous.keys() - captured.keys())}."
            )
            if preview:
                return
            if load_baseline(path) != previous:
                raise ConfigError("baseline changed during capture. Review it before retrying")
        save_baseline(path, captured, approve=exists and approve)
        typer.echo("Baseline captured.")
    except ConfigError as exc:
        config_error(exc)
    except OSError:
        config_error(ConfigError("could not access the baseline path"))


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
            started, clock = datetime.now(UTC), perf_counter()
            results = asyncio.run(run_checks(entries, concurrency, demo_origin=origin))
            apply_drift(results[-1], {entries[-1].name: captured.shape.encode()}, entries[-1].name)
            duration = round((perf_counter() - clock) * 1000, 3)
        typer.echo("Local demo. Some checks intentionally fail, so exit code 1 is expected.")
        emit(Run(started, results, fail_on_warning, duration, demo=True), output_dir)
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
