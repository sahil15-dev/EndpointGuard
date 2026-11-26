# CLI reference

Examples use the installed `endpointguard` executable. In PowerShell without activation, use `& .\.venv\Scripts\endpointguard.exe` in its place. On Unix-like systems, use `.venv/bin/endpointguard`.

| Command | Behavior |
| --- | --- |
| `endpointguard init [FILE]` | Atomically writes a starter configuration, defaulting to `endpointguard.yaml`. Refuses existing destinations. |
| `endpointguard validate CONFIG` | Validates YAML, including environment references, without DNS or HTTP. |
| `endpointguard run CONFIG -o REPORTS` | Runs checks and writes three report artifacts. `--baseline FILE` adds comparison. |
| `endpointguard diff CONFIG --baseline FILE -o REPORTS` | Runs checks with comparison and previews changes in the terminal. Leaves the baseline intact. |
| `endpointguard baseline CONFIG -o FILE` | Captures structural evidence from passing GET checks. `--preview` reviews an existing baseline and `--approve` permits replacement. |
| `endpointguard report REPORT.json -o DIRECTORY` | Reads v1 or v2 JSON offline and writes `report.html`. |
| `endpointguard demo -o REPORTS` | Runs the seven built-in checks on a temporary loopback server. |
| `endpointguard version` and `endpointguard help` | Show the version and command help. |

The `run`, `diff`, and `baseline` commands take repeatable `--endpoint NAME` options. Their default is all configured endpoints. The network commands accept `--concurrency 1..16` and default to 4. `run`, `diff`, and `demo` accept `--fail-on-warning`. Their report directory defaults to `reports`.

- **0** means the command succeeded. A baseline preview can show breaking changes and still exit 0 because it only reviews a proposed replacement.
- **1** means an endpoint check failed, suitable JSON evidence could not be captured, or a warning failed the run under `--fail-on-warning`. The default demo returns 1 intentionally.
- **2** means invalid configuration, CLI usage, or file access. For a failed run, inspect the terminal evidence and generated artifacts before changing thresholds.

See [baseline approval](schema-drift.md) and [report formats](reporting.md).
