"""Create synthetic offline Chrome regression fixtures in reports/visual."""

from datetime import UTC, datetime
from pathlib import Path

from endpointguard.checks import Result
from endpointguard.drift import Change, Structure
from endpointguard.evidence import Issue
from endpointguard.report import Run, html

OUT = Path("reports/visual")


def passed(name: str) -> Result:
    return Result(name, 1, latencies=[12.5], statuses=[200])


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    advisory = passed("Warning — retry")
    advisory.warnings.append(
        Issue("retry", "A transient failure triggered a retry", blocking=False)
    )
    drift = passed("Nested contract")
    drift.changes = [
        Change(
            "$.items[].amount",
            "nullable",
            Structure(("integer",), True),
            Structure(("integer", "null"), True),
        ),
        Change("$.items[].unit", "added", after=Structure(("string",), False)),
    ]
    drift.drift_count, drift.breaking_count = 2, 1
    drift.issues.append(Issue("drift", "Potentially breaking response-shape drift"))
    fixtures = {
        "passed": [passed("Pass")],
        "warnings-drift": [advisory, drift],
        "empty": [],
        "large": [passed(f"Endpoint {number:03}") for number in range(100)],
        "text": [
            passed("LongName" * 8),
            passed("東京 · Καλημέρα · café 🚀"),
            passed('<img src="bad" onerror="window.bad=1">'),
        ],
    }
    for name, results in fixtures.items():
        output = html(Run(datetime(2025, 1, 1, tzinfo=UTC), results))
        (OUT / f"{name}.html").write_text(output, encoding="utf-8")
        if name == "warnings-drift":
            (OUT / "no-js.html").write_text(
                output.split("<script>")[0] + "</body></html>", encoding="utf-8"
            )


if __name__ == "__main__":
    main()
