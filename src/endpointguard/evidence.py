from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

JSON_TYPES = frozenset({"null", "boolean", "integer", "number", "string", "object", "array"})
TYPE_NAMES = {
    type(None): "null",
    bool: "boolean",
    int: "integer",
    float: "number",
    str: "string",
    dict: "object",
    list: "array",
}
MAX_SCHEMA_ERRORS = 6
MAX_DRIFT_DETAILS = 100

# Code maps to category, severity, and support guidance.
ISSUE_RULES = {
    "destination": ("Destination", "critical", "Review DNS and the configured public destination."),
    "timeout": ("Availability", "high", "Check service availability and the attempt timeout."),
    "connection": (
        "Availability",
        "high",
        "Check DNS, connectivity, and the service TLS certificate.",
    ),
    "status": ("HTTP", "high", "Check the expected status and review the service logs."),
    "body_limit": ("Response", "high", "Check response size and identity encoding support."),
    "json": ("Contract", "high", "Check that the service returned a valid JSON response."),
    "schema": ("Contract", "high", "Review the response structure and the configured schema."),
    "drift": ("Drift", "high", "Review the structural comparison before approving a new baseline."),
    "freshness": ("Freshness", "medium", "Check the timestamp source, format, and system clocks."),
    "headers": ("HTTP", "medium", "Verify the required headers on the response."),
    "latency": ("Performance", "medium", "Review the recorded samples and configured budget."),
    "shape": ("Contract", "medium", "Review the nesting depth of the response."),
    "retry": ("Availability", "low", "Review transient errors if retries recur."),
    "baseline_missing": ("Drift", "informational", "Capture a baseline for this endpoint."),
    "drift_addition": ("Drift", "low", "Review the changes before approving a new baseline."),
    "drift_limit": ("Drift", "informational", "Use a more narrowly scoped response for review."),
}
SEVERITY_RANK = {"informational": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
CONTEXT = {
    "destination": ("Only permitted public IP addresses", "DNS answers did not satisfy policy"),
    "timeout": ("Response completed within the configured timeout", "Attempt deadline exceeded"),
    "connection": ("A completed HTTP exchange", "Transport error before completion"),
    "status": ("The configured HTTP status", "A different HTTP status"),
    "body_limit": ("Up to 1 MiB using identity encoding", "Body size or encoding outside policy"),
    "json": ("A valid JSON response", "Body could not be parsed as JSON"),
    "schema": ("JSON matching the configured contract", "Contract validation was incomplete"),
    "drift": (
        "Structure compatible with the approved shape",
        "Structure changed or was unavailable",
    ),
    "freshness": ("A current, timezone-aware timestamp", "Freshness condition could not be met"),
    "headers": ("All configured response headers", "One or more required headers absent"),
    "latency": ("Response timing within budget", "Measured latency above budget"),
    "shape": ("A response nested within the supported depth", "Nesting depth exceeded"),
    "retry": ("A completed attempt", "Transient failure led to another attempt"),
    "baseline_missing": ("An approved shape for comparison", "No matching baseline entry"),
    "drift_addition": ("Comparison to the approved shape", "Nonbreaking changes observed"),
    "drift_limit": (
        "A bounded comparison preview",
        "Additional details remain outside the preview",
    ),
}
SCHEMA_RULES = {
    "type": "A value matching the configured JSON type",
    "required": "All required object properties present",
    "additionalProperties": "Only permitted object properties",
    "unevaluatedProperties": "Only permitted object properties",
    "properties": "Properties matching the configured constraints",
    "propertyNames": "Property names matching the configured constraint",
    "dependentRequired": "All dependent properties present",
    "minProperties": "At least the configured number of object properties",
    "maxProperties": "At most the configured number of object properties",
    "items": "Array elements matching the configured rule",
    "prefixItems": "Array positions matching the configured rules",
    "unevaluatedItems": "Only permitted array elements",
    "uniqueItems": "Distinct array elements",
    "contains": "Array meeting the configured matching-element rule",
    "minContains": "Enough matching array elements",
    "maxContains": "At most the configured number of matching array elements",
    "minItems": "At least the configured number of array elements",
    "maxItems": "At most the configured number of array elements",
    "minLength": "A string at least the configured length",
    "maxLength": "A string at most the configured length",
    "pattern": "A string matching the configured pattern",
    "const": "The configured constant",
    "enum": "One of the configured allowed values",
    "minimum": "A number within the configured bounds",
    "maximum": "A number within the configured bounds",
    "exclusiveMinimum": "A number within the configured bounds",
    "exclusiveMaximum": "A number within the configured bounds",
    "multipleOf": "A number matching the configured multiple",
    "anyOf": "At least one configured subschema matches",
    "oneOf": "Exactly one configured subschema matches",
    "allOf": "All configured subschemas match",
    "not": "The prohibited subschema does not match",
    "schema": "A value satisfying the configured schema",
}


def json_type(value: Any) -> str:
    return TYPE_NAMES[type(value)]


def safe_path(parts: Iterable[str | int], public_fields: frozenset[str]) -> str:
    path = "$"
    for part in parts:
        if isinstance(part, int):
            segment = f"[{part}]"
        elif part == "[]":
            segment = part
        else:
            segment = "." + (part if part in public_fields else "*")
        if len(path) + len(segment) > 240:
            return path + ".…"
        path += segment
    return path


@dataclass(frozen=True)
class Issue:
    code: str
    message: str
    path: str | None = None
    keyword: str | None = None
    expected: str | None = None
    actual: str | None = None
    blocking: bool = True
    sample: int | None = None

    def export(self) -> dict[str, Any]:
        rule = "drift_addition" if self.code == "drift" and not self.blocking else self.code
        category, severity, guidance = ISSUE_RULES[rule]
        default_expected, default_actual = CONTEXT[rule]
        return {
            "code": self.code,
            "message": self.message,
            "path": self.path,
            "keyword": self.keyword,
            "expected": self.expected or default_expected,
            "actual": self.actual or default_actual,
            "blocking": self.blocking,
            "sample": self.sample,
            "rule": category,
            "severity": severity,
            "guidance": guidance,
        }


def schema_issue(keyword: str, path: str, actual_type: str, expected_type: Any = None) -> Issue:
    expected = SCHEMA_RULES[keyword]
    if keyword == "type":
        choices = expected_type if isinstance(expected_type, list) else [expected_type]
        if choices and all(isinstance(kind, str) and kind in JSON_TYPES for kind in choices):
            expected = f"JSON type: {', '.join(sorted(set(choices)))}"
    return Issue(
        "schema",
        "Response violates the configured JSON Schema",
        path,
        keyword,
        expected,
        f"Observed JSON {actual_type}",
    )
