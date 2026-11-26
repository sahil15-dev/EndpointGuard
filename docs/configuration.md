# Configuration reference

Supply a UTF-8 YAML file up to 1 MiB. Use `allowlist` for the exact URLs you are authorized to check and `endpoints` for the checks to run.

```yaml
allowlist:
  - https://api.example.com/health
endpoints:
  - name: API health
    url: https://api.example.com/health
    method: GET
    headers:
      Authorization: "Bearer ${ENDPOINTGUARD_API_TOKEN}"
    query:
      region: northeast
    timeout: 3
    expected_status: 200
    latency_limit_ms: 750
    samples: 5
    retries: 1
    required_headers: [Content-Type]
    report_fields: [updated_at]
    schema:
      type: object
      required: [updated_at]
      properties:
        updated_at: {type: string}
    freshness:
      pointer: /updated_at
      max_age_seconds: 300
```

Provide `ENDPOINTGUARD_API_TOKEN` in the process environment. In CI, map your secret store entry to the variable. In an interactive PowerShell 7.2 or newer session, use:

```powershell
$env:ENDPOINTGUARD_API_TOKEN = Read-Host 'API token' -MaskInput
```

Run only against a service you are authorized to check. Review the configured method, URL, query, and headers together before running. Use HTTPS when passing credentials. Endpoint labels should be safe to publish. Reports omit URLs, raw response bodies, and request headers. Field paths use `*` for properties outside `report_fields`. Baseline files retain structural field names.

| Field | Default | Accepted values |
| --- | --- | --- |
| `name` | Required | Unique label, 1–64 characters. Use letters, digits, spaces, dots, underscores, and hyphens. Start with a letter or digit. |
| `url` | Required | Absolute HTTP(S) URL present in the allowlist. User info and fragments are rejected. |
| `method` | GET | GET or HEAD. |
| `headers` | Empty | Mapping of valid request header names to scalar values. Host, connection, framing, and proxy headers are reserved. |
| `query` | Empty | Mapping of query parameters to scalar values. Keys also specified in the URL query are overridden. |
| `timeout` | 5 | Seconds per attempt, 0.1–30, including DNS and the response read. |
| `expected_status` | 200 | Integer HTTP status code, 100–599. |
| `latency_limit_ms` | Disabled | p95 ceiling in milliseconds, 1–30,000. |
| `samples` | 1 | Sequential samples per endpoint, 1–20. |
| `retries` | 0 | Additional attempts per sample, 0–3. |
| `required_headers` | Empty | List of case-insensitive response header names. |
| `report_fields` | Empty | Up to 100 property names explicitly cleared for display in reports. Names use letters, digits, underscores, or hyphens and start with a letter or underscore. Credential-like names are rejected. |
| `schema` | Disabled | Draft 2020-12 mapping or boolean. References stay in the document. |
| `freshness` | Disabled | `pointer` is a JSON Pointer. `max_age_seconds` is 0–31,536,000. The timestamp must include a timezone offset and may use a trailing `Z`. Future values fail the check. |

Interpolate `${VARIABLE}` in header and query values. An unset variable fails configuration validation. HEAD checks cannot use schema or freshness rules. Use unique string keys in YAML mappings. Run `endpointguard validate CONFIG` to catch syntax and configuration errors without contacting the endpoints.

Retries apply to transport errors, timeouts, and unexpected HTTP 408, 429, 500, 502, 503, or 504 responses. Each retry waits 100, 200, or 400 milliseconds. Recovered failures appear as warnings. Use `--fail-on-warning` to include warnings in the run verdict.

## Baselines

Use `endpointguard baseline CONFIG -o FILE` to capture passing GET results. Capture aggregates object fields across samples and array elements. Properties observed on every object of the same shape are treated as required. Fields becoming optional, removed fields, and type differences are potentially breaking. New fields and optional fields becoming required are reported as nonbreaking. Empty arrays do not establish element structure. Observed JSON values are never stored. Field names outside the supported identifier syntax, or matching common credential names or known request values, are omitted.

The destination directory must exist and support hard links for race-safe first capture. Review a replacement with `--preview` and use `--approve` to replace it explicitly. See [schema drift](schema-drift.md).
