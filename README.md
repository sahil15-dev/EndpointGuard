# EndpointGuard

EndpointGuard is a Python CLI that runs read-only reliability and contract checks against APIs you are authorized to monitor. Use it after deployments or in CI to catch changes that an HTTP 200 alone misses, such as stale timestamps, missing headers, slow responses, and incompatible JSON.

## 60-second quickstart

From the repository root in PowerShell, with Python 3.11 or newer:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\endpointguard.exe demo --output-dir reports
$LASTEXITCODE
Invoke-Item .\reports\report.html
```

The demo intentionally returns exit code **1**. It binds only to `127.0.0.1` on an ephemeral port, shuts down automatically, and needs no API keys. The output directory also contains `report.json` and JUnit `report.xml`. On Unix shells, use `.venv/bin/python` and `.venv/bin/endpointguard`.

## What it checks

- **Availability and performance.** Validate the HTTP status, cap each attempt with a timeout, retry transient failures with bounded backoff, and set a p95 latency limit.
- **Response contracts.** Require headers, validate JSON against Draft 2020-12, and check the age of a timestamp at a JSON Pointer.
- **Response-shape drift.** Compare approved snapshots with observed fields, types, nullability, optionality, nested objects, and array elements.
- **Reports.** Read the Rich terminal table or use JSON, JUnit XML, and standalone HTML with p50 and p95 charts.

## CLI

Edit [examples/checks.yaml](examples/checks.yaml) to point both `url` and `allowlist` at an authorized API. The sample uses an example domain.

```powershell
$eg = '.\.venv\Scripts\endpointguard.exe'
& $eg run examples/checks.yaml --endpoint 'API health' --concurrency 4 -o reports
& $eg baseline examples/checks.yaml -o checks.baseline.json
& $eg run examples/checks.yaml --baseline checks.baseline.json --fail-on-warning -o reports
& $eg baseline examples/checks.yaml -o checks.baseline.json --approve
& $eg version
& $eg help
```

Repeat `--endpoint` to select several checks. Concurrency accepts 1–16, with a default of 4. Baseline capture requires passing GET checks that return JSON. Review the changes before using `--approve` to replace a baseline.

| Exit code | Meaning |
| --- | --- |
| 0 | All checks passed, or the requested utility command succeeded |
| 1 | A check failed, baseline capture failed a check, or strict warning handling failed a run |
| 2 | Configuration, filesystem, or command usage error |

## Configuration

The top-level `allowlist` contains exact approved URLs and `endpoints` contains 1–100 named checks. The [configuration reference](docs/configuration.md) includes defaults, a full example, and environment-variable setup.

| Field | Purpose |
| --- | --- |
| `name`, `url`, `method` | Unique human-readable name and approved URL. Method defaults to GET and can be HEAD. |
| `headers`, `query` | Request headers and query parameters. Values support `${VARIABLE}` interpolation. |
| `timeout`, `samples`, `retries` | Per-attempt seconds, number of samples, and retries per sample. |
| `expected_status`, `required_headers` | Expected HTTP status and required response header names. |
| `latency_limit_ms` | Maximum allowed p95 in milliseconds. |
| `schema` | Inline JSON Schema Draft 2020-12, with document-local references. |
| `freshness` | JSON Pointer and maximum age of a timezone-aware timestamp. |

## Architecture

```mermaid
flowchart LR
    CLI[Typer CLI] --> Config[YAML configuration]
    Config --> Checks[Bounded async HTTPX checks]
    Checks --> Contract[Status, headers, schema, freshness]
    Checks --> Drift[Response-shape comparison]
    Baseline[(Approved baseline)] --> Drift
    Contract --> Reports[Terminal, JSON, JUnit, HTML]
    Drift --> Reports
```

Each destination is resolved and checked against address restrictions. Connections use the validated IP while retaining the original HTTP host and TLS identity. Redirect following and environment proxies are disabled. Normal runs reject private and loopback destinations. The built-in demo can reach only its own bound loopback origin.

## Demo output

The verified PowerShell demo run produced **2 passed, 5 failed**. The table below summarizes the report. Timing values vary by run.

| Endpoint | Result | From the report |
| --- | --- | --- |
| Healthy | PASS | HTTP 200 and valid contract |
| Slow | FAIL | p95 exceeded 75 ms |
| Broken contract | FAIL | Response violates the configured JSON Schema |
| Stale timestamp | FAIL | Timestamp is stale, missing, future, or invalid |
| HTTP error | FAIL | Expected HTTP 200, received HTTP 500 |
| Flaky | PASS | A transient failure triggered a retry |
| Schema drift | FAIL | `$.items[].id` changed from integer to string and `$.items[].label` was added |

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/demo-report-dark.png">
  <img alt="EndpointGuard demo report showing seven endpoint results, latency charts, and schema drift details" src="docs/demo-report-light.png">
</picture>

## Development

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m mypy
.\.venv\Scripts\python.exe -m pytest --cov=endpointguard --cov-report=term-missing --cov-fail-under=85
```

Tests use mocked HTTP responses and the local demo. CI covers Python 3.11, 3.12, and 3.13 on Windows and Ubuntu. The manual **Local demo** workflow uploads the generated reports.

## Related tools

| Tool | When to use it |
| --- | --- |
| EndpointGuard | Run a fixed set of authorized GET and HEAD health and contract checks, including freshness and observed drift. |
| Schemathesis | Generate property-based API tests from interface specifications. [Documentation](https://schemathesis.readthedocs.io/en/stable/) |
| Postman | Build request collections with scripted assertions and run those collections manually or in automation. [Documentation](https://learning.postman.com/docs/collections/running-collections/running-collections-overview) |
| Pact | Verify contracts derived from concrete interactions that consumers exercise. [Documentation](https://docs.pact.io/) |

## Limitations

- Response-shape drift reflects observed samples. An empty array supplies no element type evidence, and rare variants may require more samples. Schema rules remain the source of truth for expected contracts.
- The latency statistic covers completed final attempts and excludes DNS resolution and retry backoff. Each attempt uses a new connection, so the measurement includes connection setup.
- Successful GET responses need an identity encoding and may contain up to 1 MiB. HEAD checks cover status, latency, and header presence.
- The public-address policy uses the first validated DNS answer. Private endpoints, redirects, proxy-based access, and custom CA bundles are outside the current CLI scope.

[MIT License](LICENSE)
