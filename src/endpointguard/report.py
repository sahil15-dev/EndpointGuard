import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from xml.etree import ElementTree as ET

from jinja2 import Environment, PackageLoader, select_autoescape
from rich.console import Console
from rich.table import Table
from rich.text import Text

from . import __version__
from .checks import Result
from .config import ConfigError


@dataclass(frozen=True)
class Run:
    started: datetime
    results: list[Result]
    fail_on_warning: bool = False

    def failed(self, result: Result) -> bool:
        return result.failed or (self.fail_on_warning and bool(result.warnings))

    def as_dict(self) -> dict[str, Any]:
        endpoints = []
        for result in self.results:
            endpoints.append(
                {
                    "name": result.name,
                    "status": "failed" if self.failed(result) else "passed",
                    "samples": result.samples,
                    "statuses": result.statuses,
                    "p50_ms": result.percentile(0.50),
                    "p95_ms": result.percentile(0.95),
                    "issues": [asdict(issue) for issue in result.issues],
                    "warnings": [asdict(warning) for warning in result.warnings],
                    "drift": [asdict(change) for change in result.changes],
                }
            )
        failed = sum(self.failed(result) for result in self.results)
        return {
            "format": 1,
            "version": __version__,
            "started_at": self.started.isoformat(),
            "status": "failed" if failed else "passed",
            "failed": failed,
            "passed": len(self.results) - failed,
            "fail_on_warning": self.fail_on_warning,
            "endpoints": endpoints,
        }


def terminal(run: Run, console: Console) -> None:
    table = Table(title="EndpointGuard", expand=True)
    for heading in ("Endpoint", "Result", "p50 / p95 (ms)", "Details"):
        table.add_column(heading)
    for item in run.as_dict()["endpoints"]:
        failed = item["status"] == "failed"
        p50, p95 = item["p50_ms"], item["p95_ms"]
        notes = [entry["message"] for entry in item["issues"] + item["warnings"]]
        notes.extend(f"{change['path']} {change['kind']}" for change in item["drift"])
        table.add_row(
            Text(item["name"]),
            Text("FAIL" if failed else "PASS", style="red" if failed else "green"),
            f"{p50:.1f} / {p95:.1f}" if p95 is not None else "-",
            Text("\n".join(notes) or "-"),
        )
    console.print(table)


def junit(run: Run) -> str:
    summary = run.as_dict()
    suite = ET.Element(
        "testsuite",
        {
            "name": "EndpointGuard",
            "tests": str(len(run.results)),
            "failures": str(summary["failed"]),
            "timestamp": summary["started_at"],
        },
    )
    for item in summary["endpoints"]:
        case = ET.SubElement(suite, "testcase", name=item["name"], classname="endpointguard")
        if item["status"] == "failed":
            details = item["issues"] + item["warnings"]
            failure = ET.SubElement(case, "failure", message=details[0]["message"])
            failure.text = "\n".join(f"{issue['code']}: {issue['message']}" for issue in details)
        output = [entry["message"] for entry in item["warnings"]]
        output.extend(f"{change['path']} {change['kind']}" for change in item["drift"])
        if output:
            ET.SubElement(case, "system-out").text = "\n".join(output)
    ET.indent(suite)
    return ET.tostring(suite, encoding="unicode", xml_declaration=True) + "\n"


def html(run: Run) -> str:
    data = run.as_dict()
    scale = max((item["p95_ms"] or 0 for item in data["endpoints"]), default=0) or 1
    environment = Environment(
        loader=PackageLoader("endpointguard", package_path=""),
        autoescape=select_autoescape(("html",)),
    )
    return environment.get_template("report.html").render(run=data, scale=scale) + "\n"


def write_reports(run: Run, directory: Path) -> None:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        for name, contents in (
            ("report.json", json.dumps(run.as_dict(), indent=2) + "\n"),
            ("report.xml", junit(run)),
            ("report.html", html(run)),
        ):
            temp = None
            try:
                with NamedTemporaryFile(
                    mode="w",
                    dir=directory,
                    encoding="utf-8",
                    delete=False,
                ) as stream:
                    temp = Path(stream.name)
                    stream.write(contents)
                temp.replace(directory / name)
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
    except OSError:
        raise ConfigError("could not write reports to the output directory") from None
