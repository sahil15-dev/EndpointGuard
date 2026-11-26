# Report formats

Each run writes `report.json`, `report.xml`, and `report.html`. The terminal, JUnit and HTML share the same final outcome. A run can pass with advisory findings. `--fail-on-warning` changes the endpoint and run verdict without turning an advisory into a blocking check issue.

## JSON format 2

The integer `format` is the format version. Top-level fields describe `version`, UTC `started_at`, `passed`, `failed`, `status`, `fail_on_warning`, optional `duration_ms`, and whether this is a synthetic `demo`. The `endpoints` array keeps the configured order.

Each endpoint contains `name`, `status`, planned `samples`, HTTP `statuses`, completed `latencies_ms`, `p50_ms`, `p95_ms`, optional `budget_ms`, and retry count. Samples and status arrays describe the same completed final attempts in order. Durations use milliseconds. See [architecture](architecture.md) for timing boundaries.

The `issues` and `warnings` arrays contain structured condition records. Each has a stable `code`, `severity`, `blocking`, categorized `rule`, public `message`, safe `expected` and `actual` descriptions, and `guidance`. The sample number, masked path, and allowlisted validator keyword are present where available. Each sample emits up to six schema violations plus a notice if more were observed.

| Severity | Finding |
| --- | --- |
| Critical | Destination rejected by address policy |
| High | Timeout, connection, HTTP status, body limits, JSON/schema failure, or blocking drift |
| Medium | Header, freshness, latency, or response-depth failure |
| Low | Retry or nonbreaking drift |
| Informational | Missing baseline or bounded drift preview |

A `drift` record includes `path`, human-readable `kind`, `category`, `breaking`, and optional `before` and `after` shapes. A shape contains JSON `types`, `required` when applicable, and `nullable`. A missing side denotes a field that was absent. The full counts `drift_count` and `breaking_count` remain available when the list is limited to 100 entries.

## Re-render a saved report

```powershell
.\.venv\Scripts\endpointguard.exe report reports/report.json -o reports/review
```

The offline command reads up to 32 MiB, validates the supported v1 or v2 structure, normalizes issue text to known safe forms, and HTML-escapes rendered values. It never fetches original endpoints. Version 1 has summary timings only and limited structural metadata. The viewer masks legacy field names, shows the measurements available, and leaves the input file intact. Endpoint labels and v2 field labels are treated as public report metadata.

The HTML works from disk with embedded CSS, SVG, and JavaScript. With JavaScript disabled, endpoint and drift panels start open and the search controls stay hidden. Print views expose report evidence and omit controls.
