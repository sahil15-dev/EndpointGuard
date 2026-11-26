import json
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from jinja2 import Environment, PackageLoader, select_autoescape
from rich.console import Console
from rich.table import Table
from rich.text import Text

from . import __version__
from .checks import Result
from .drift import Change, Structure
from .errors import ConfigError
from .evidence import SEVERITY_RANK
from .paths import local_path, write_file

REPORT_FORMAT = 2
ARTIFACTS = ("report.json", "report.xml", "report.html")
TEMPLATE = Environment(
    loader=PackageLoader("endpointguard", package_path=""),
    autoescape=select_autoescape(("html",)),
    trim_blocks=True,
    lstrip_blocks=True,
)


def structure_data(value: Structure | None) -> dict[str, Any] | None:
    if value is None:
        return None
    return {"types": list(value.types), "required": value.required, "nullable": value.nullable}


def change_data(change: Change) -> dict[str, Any]:
    return {
        "path": change.path,
        "kind": change.kind,
        "category": change.category,
        "breaking": change.breaking,
        "before": structure_data(change.before),
        "after": structure_data(change.after),
    }


@dataclass(frozen=True)
class Run:
    started: datetime
    results: list[Result]
    fail_on_warning: bool = False
    duration_ms: float | None = None
    demo: bool = False

    def failed(self, result: Result) -> bool:
        return result.failed or (self.fail_on_warning and bool(result.warnings))

    def as_dict(self) -> dict[str, Any]:
        endpoints = [
            {
                "name": result.name,
                "status": "failed" if self.failed(result) else "passed",
                "samples": result.samples,
                "statuses": result.statuses,
                "latencies_ms": result.latencies,
                "p50_ms": result.percentile(0.50),
                "p95_ms": result.percentile(0.95),
                "budget_ms": result.budget_ms,
                "retries": sum(issue.code == "retry" for issue in result.warnings),
                "issues": [issue.export() for issue in result.issues],
                "warnings": [warning.export() for warning in result.warnings],
                "drift": [change_data(change) for change in result.changes],
                "drift_count": result.drift_count,
                "breaking_count": result.breaking_count,
            }
            for result in self.results
        ]
        failed = sum(self.failed(result) for result in self.results)
        return {
            "format": REPORT_FORMAT,
            "version": __version__,
            "started_at": self.started.isoformat(),
            "status": "failed" if failed else "passed",
            "failed": failed,
            "passed": len(self.results) - failed,
            "fail_on_warning": self.fail_on_warning,
            "duration_ms": self.duration_ms,
            "demo": self.demo,
            "endpoints": endpoints,
        }


def describe_issue(issue: dict[str, Any]) -> str:
    context = [issue[key] for key in ("keyword", "path") if issue[key]]
    return str(issue["message"]) + (f" ({' / '.join(context)})" if context else "")


def structure_text(value: dict[str, Any] | None) -> str:
    if value is None:
        return "-"
    requirement = {True: "required", False: "optional", None: ""}[value["required"]]
    return " / ".join(part for part in (" | ".join(value["types"]), requirement) if part)


def describe_change(change: dict[str, Any]) -> str:
    classification = "potentially breaking" if change["breaking"] else "nonbreaking"
    before, after = structure_text(change["before"]), structure_text(change["after"])
    return f"{change['path']} {change['kind']} ({classification}) {before} -> {after}"


def terminal(run: Run, console: Console, *, preview: bool = False) -> None:
    table = Table(title="Baseline preview" if preview else "Endpoint Guard", expand=True)
    for heading in ("Endpoint", "Result", "Latency (ms)", "Details"):
        table.add_column(heading)
    for item in run.as_dict()["endpoints"]:
        failed = item["status"] == "failed"
        p50, p95 = item["p50_ms"], item["p95_ms"]
        timing = "-"
        if len(item["latencies_ms"]) > 1:
            timing = f"p50 {p50:.1f} / p95 {p95:.1f}"
        elif p50 is not None:
            timing = f"{p50:.1f} (1 sample)"
        notes = [describe_issue(entry) for entry in item["issues"] + item["warnings"]]
        notes.extend(describe_change(change) for change in item["drift"])
        table.add_row(
            Text(str(item["name"]).encode(console.encoding, "replace").decode(console.encoding)),
            Text("FAIL" if failed else "PASS", style="red" if failed else "green"),
            timing,
            Text(
                ("\n".join(notes) or "-")
                .encode(console.encoding, "replace")
                .decode(console.encoding)
            ),
        )
    console.print(table)


def junit(run: Run) -> str:
    summary = run.as_dict()
    suite = ET.Element(
        "testsuite",
        {
            "name": "Endpoint Guard",
            "tests": str(len(run.results)),
            "failures": str(summary["failed"]),
            "timestamp": summary["started_at"],
        },
    )
    if run.duration_ms is not None:
        suite.set("time", f"{run.duration_ms / 1000:.3f}")
    for item in summary["endpoints"]:
        case = ET.SubElement(suite, "testcase", name=item["name"], classname="endpointguard")
        if item["status"] == "failed":
            details = item["issues"] + item["warnings"]
            failure = ET.SubElement(case, "failure", message=details[0]["message"])
            failure.text = "\n".join(
                f"{issue['code']}: {describe_issue(issue)}" for issue in details
            )
        output = [describe_issue(entry) for entry in item["warnings"]]
        output.extend(describe_change(change) for change in item["drift"])
        if output:
            ET.SubElement(case, "system-out").text = "\n".join(output)
    ET.indent(suite)
    return ET.tostring(suite, encoding="unicode", xml_declaration=True) + "\n"


def render(data: dict[str, Any]) -> str:
    endpoints = sorted(
        (dict(item) for item in data["endpoints"]), key=lambda item: item["status"] != "failed"
    )
    latency_endpoints = [
        item for item in endpoints if item["latencies_ms"] or item["p95_ms"] is not None
    ]
    maximum = max(
        (
            max(item["latencies_ms"] + [item["budget_ms"] or 0, item["p95_ms"] or 0])
            for item in latency_endpoints
        ),
        default=0,
    )
    # Round the shared axis up to a readable multiple of four.
    step = 10 ** max(0, math.floor(math.log10(max(maximum / 4, 1))))
    scale = max(4 * step, math.ceil(maximum / (4 * step)) * 4 * step)
    highest = max(
        (
            item["p95_ms"]
            for item in endpoints
            if len(item["latencies_ms"]) >= 2
            or (data["format"] == 1 and item["p95_ms"] is not None and item["samples"] > 1)
        ),
        default=None,
    )
    for entry in endpoints:
        entry["severity_rank"] = max(
            (SEVERITY_RANK[issue["severity"]] for issue in entry["issues"] + entry["warnings"]),
            default=-1,
        )
    return (
        TEMPLATE.get_template("report.html").render(
            run=data,
            endpoints=endpoints,
            latency_endpoints=latency_endpoints,
            total=len(endpoints),
            warnings=sum(len(item["warnings"]) for item in endpoints),
            breaking=sum(item["breaking_count"] for item in endpoints),
            has_drift=any(item["drift"] for item in endpoints),
            highest=highest,
            scale=scale,
            ticks=[scale * fraction / 4 for fraction in range(5)],
        )
        + "\n"
    )


def html(run: Run) -> str:
    return render(run.as_dict())


def output_directory(directory: Path, *protected: Path | None) -> None:
    local_path(directory)
    try:
        # A valid input with an unusual filename must never become an output artifact.
        targets = {(directory / name).resolve() for name in ARTIFACTS}
        if any(path is not None and path.resolve() in targets for path in protected):
            raise ConfigError("choose an output directory that preserves the input files")
        directory.mkdir(parents=True, exist_ok=True)
    except (OSError, RuntimeError):
        raise ConfigError("could not open the output directory") from None


def write_reports(run: Run, directory: Path) -> None:
    output_directory(directory)
    try:
        for name, contents in zip(
            ARTIFACTS,
            (
                json.dumps(run.as_dict(), indent=2, allow_nan=False) + "\n",
                junit(run),
                html(run),
            ),
            strict=True,
        ):
            write_file(directory / name, contents, replace=True)
    except OSError:
        raise ConfigError("could not write reports to the output directory") from None
