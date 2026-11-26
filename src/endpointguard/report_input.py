import json
import math
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from .checks import percentile
from .config import SENSITIVE
from .drift import CHANGE_KINDS, Change, Structure
from .errors import ConfigError
from .evidence import JSON_TYPES, MAX_DRIFT_DETAILS, SCHEMA_RULES, Issue
from .paths import read_file
from .report import change_data

MAX_REPORT_BYTES = 32 * 1024 * 1024
PATH = re.compile(r"\$(?:\.[A-Za-z_][A-Za-z_0-9-]{0,63}|\.\*|\[\d{0,9}\])*(?:\.…)?")
FIELD_PART = re.compile(r"\.([A-Za-z_][A-Za-z_0-9-]{0,63})")
VERSION = re.compile(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}")
NUMBER = r"[0-9]{1,10}(?:\.[0-9]{1,8})?(?:e[+-][0-9]{1,3})?"
ISSUES = {
    "destination": ("Destination did not resolve exclusively to public IPs",),
    "timeout": ("Request exceeded its timeout",),
    "connection": ("Could not complete the HTTP request",),
    "body_limit": ("Response is compressed or exceeds 1 MiB",),
    "json": ("Response body is not valid JSON",),
    "schema": (
        "Response violates the configured JSON Schema",
        "Additional schema violations omitted",
        "Configured JSON Schema could not be evaluated",
    ),
    "freshness": ("Timestamp is stale, missing, future, or invalid",),
    "shape": ("JSON nesting exceeds the supported depth",),
    "drift": (
        "Potentially breaking response-shape drift",
        "No JSON response available for baseline comparison",
    ),
    "drift_addition": ("Nonbreaking response-shape drift",),
    "drift_limit": ("Additional drift details omitted",),
    "baseline_missing": ("Endpoint is missing from baseline",),
    "retry": ("A transient failure triggered a retry",),
    "status": ("Unexpected HTTP response status",),
    "headers": ("Required response headers missing",),
    "latency": ("Measured latency exceeded the configured budget",),
}
DYNAMIC_MESSAGES = {
    "status": r"Expected HTTP [1-5][0-9]{2}, received HTTP [1-5][0-9]{2}",
    "headers": r"[0-9]{1,7} required response header\(s\) missing",
    "latency": rf"(?:p95|Latency) exceeded {NUMBER} ms",
}
CONDITIONS = {
    "status": (r"HTTP [1-5][0-9]{2}", r"HTTP [1-5][0-9]{2}"),
    "latency": (rf"At most {NUMBER} ms", rf"{NUMBER} ms"),
    "freshness": (
        rf"Timezone-aware timestamp at most {NUMBER} seconds old",
        r"No timestamp meeting the freshness condition",
    ),
}


def object_of(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError
    return value


def list_of(value: Any, maximum: int) -> list[Any]:
    if not isinstance(value, list) or len(value) > maximum:
        raise ValueError
    return value


def integer(value: Any, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError
    return value


def optional_ms(value: Any) -> float | None:
    if value is None:
        return None
    if type(value) not in (float, int) or not math.isfinite(value) or not 0 <= value <= 86_400_000:
        raise ValueError
    return float(value)


def match(value: Any, pattern: str) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(pattern, value) else None


def structural_path(raw: Any, legacy: bool) -> str:
    if not isinstance(raw, str) or len(raw) > 244 or not PATH.fullmatch(raw):
        return "$"
    return FIELD_PART.sub(
        lambda piece: ".*" if legacy or SENSITIVE.search(piece[1]) else piece[0],
        raw,
    )


def imported_issue(raw: Any, blocking: bool, legacy: bool) -> dict[str, Any]:
    node = object_of(raw)
    code = node.get("code")
    if not isinstance(code, str) or code not in ISSUES:
        raise ValueError
    message = node.get("message")
    messages = ISSUES["drift_addition" if code == "drift" and not blocking else code]
    if not isinstance(message, str) or (
        message not in messages
        and not (code in DYNAMIC_MESSAGES and match(message, DYNAMIC_MESSAGES[code]))
    ):
        message = messages[0]
    keyword = node.get("keyword")
    path = structural_path(node["path"], legacy) if node.get("path") is not None else None
    expected, actual = (None, None)
    if code == "schema" and isinstance(keyword, str) and keyword in SCHEMA_RULES:
        expected = SCHEMA_RULES[keyword]
        if keyword == "type":
            kind_pattern = "(?:" + "|".join(sorted(JSON_TYPES)) + ")"
            expected = (
                match(
                    node.get("expected"), rf"JSON type: {kind_pattern}(?:, {kind_pattern}){{0,6}}"
                )
                or expected
            )
        actual = match(node.get("actual"), r"Observed JSON (?:" + "|".join(JSON_TYPES) + ")")
    else:
        keyword = None
        if code in CONDITIONS:
            expected_pattern, actual_pattern = CONDITIONS[code]
            expected = match(node.get("expected"), expected_pattern)
            actual = match(node.get("actual"), actual_pattern)
    sample = node.get("sample")
    return Issue(
        code,
        message,
        path,
        keyword,
        expected,
        actual,
        blocking,
        integer(sample, 1, 20) if sample is not None else None,
    ).export()


def types_of(value: Any) -> tuple[str, ...]:
    types = list_of(value, 7)
    if not types or any(not isinstance(kind, str) or kind not in JSON_TYPES for kind in types):
        raise ValueError
    return tuple(sorted(set(types)))


def structure(raw: Any) -> Structure | None:
    if raw is None:
        return None
    node = object_of(raw)
    required = node.get("required")
    if required is not None and type(required) is not bool:
        raise ValueError
    return Structure(types_of(node["types"]), required)


def imported_change(raw: Any, legacy: bool) -> dict[str, Any]:
    node = object_of(raw)
    path = structural_path(node["path"], legacy)
    if not legacy:
        category = node["category"]
        if not isinstance(category, str) or category not in CHANGE_KINDS:
            raise ValueError
        return change_data(
            Change(path, category, structure(node["before"]), structure(node["after"]))
        )
    kind = node["kind"]
    for category, (label, _) in CHANGE_KINDS.items():
        if kind == label:
            return change_data(Change(path, category))
    type_change = (
        re.fullmatch(r"Types changed \(([a-z, ]+) to ([a-z, ]+)\)", kind)
        if (isinstance(kind, str) and len(kind) < 150)
        else None
    )
    if type_change:
        return change_data(
            Change(
                path,
                "type",
                Structure(types_of(type_change[1].split(", "))),
                Structure(types_of(type_change[2].split(", "))),
            )
        )
    raise ValueError


def imported_endpoint(raw: Any, legacy: bool, strict: bool) -> dict[str, Any]:
    node = object_of(raw)
    name = node["name"]
    if (
        not isinstance(name, str)
        or not 1 <= len(name) <= 64
        or not name.isprintable()
        or "://" in name
    ):
        raise ValueError
    samples = integer(node["samples"], 1, 20)
    statuses = [integer(code, 100, 599) for code in list_of(node["statuses"], samples)]
    issues = [imported_issue(item, True, legacy) for item in list_of(node["issues"], 250)]
    warnings = [imported_issue(item, False, legacy) for item in list_of(node["warnings"], 80)]
    drift = [
        imported_change(item, legacy)
        for item in list_of(node["drift"], 3000 if legacy else MAX_DRIFT_DETAILS)
    ]
    breaking = sum(item["breaking"] for item in drift)
    count = len(drift)
    latencies: list[float] = []
    if not legacy:
        raw_timings = [optional_ms(item) for item in list_of(node["latencies_ms"], samples)]
        if None in raw_timings or len(raw_timings) != len(statuses):
            raise ValueError
        latencies = cast(list[float], raw_timings)
        count = integer(node["drift_count"], len(drift), 4_194_304)
        breaking = integer(node["breaking_count"], breaking, count - len(drift) + breaking)
    p50, p95 = optional_ms(node["p50_ms"]), optional_ms(node["p95_ms"])
    if (p50 is None) != (p95 is None) or (p50 is not None and p95 is not None and p50 > p95):
        raise ValueError
    if bool(statuses) != (p95 is not None):
        raise ValueError
    if not legacy and (p50, p95) != (percentile(latencies, 0.50), percentile(latencies, 0.95)):
        raise ValueError
    return {
        "name": name,
        "status": "failed" if issues or (strict and warnings) else "passed",
        "samples": samples,
        "statuses": statuses,
        "p50_ms": p50,
        "p95_ms": p95,
        "latencies_ms": latencies,
        "budget_ms": optional_ms(node.get("budget_ms")),
        "retries": sum(issue["code"] == "retry" for issue in warnings),
        "issues": issues,
        "warnings": warnings,
        "drift": drift[:MAX_DRIFT_DETAILS],
        "drift_count": count,
        "breaking_count": breaking,
    }


def load_report(path: Path) -> dict[str, Any]:
    try:
        data = object_of(json.loads(read_file(path, MAX_REPORT_BYTES), parse_constant=invalid))
        version = data["version"]
        format_version = integer(data["format"], 1, 2)
        stamp = datetime.fromisoformat(data["started_at"])
        strict = data["fail_on_warning"]
        demo = data.get("demo", False)
        duration = optional_ms(data.get("duration_ms"))
        if (
            not isinstance(version, str)
            or not VERSION.fullmatch(version)
            or stamp.utcoffset() is None
            or type(strict) is not bool
            or type(demo) is not bool
        ):
            raise ValueError
        endpoints = [
            imported_endpoint(node, format_version == 1, strict)
            for node in list_of(data["endpoints"], 100)
        ]
        failed = sum(node["status"] == "failed" for node in endpoints)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        raise ConfigError(
            "could not read a supported Endpoint Guard JSON report (v1 or v2)"
        ) from None
    return {
        "format": format_version,
        "version": version,
        "started_at": stamp.astimezone(UTC).isoformat(),
        "fail_on_warning": strict,
        "demo": demo,
        "duration_ms": duration,
        "status": "failed" if failed else "passed",
        "failed": failed,
        "passed": len(endpoints) - failed,
        "endpoints": endpoints,
    }


def invalid(value: str) -> Any:
    raise ValueError
