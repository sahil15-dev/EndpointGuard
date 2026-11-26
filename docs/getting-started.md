# Getting started

Use Python 3.11–3.13. Install from a local clone and run the synthetic demo.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
$eg = '.\.venv\Scripts\endpointguard.exe'
& $eg demo -o reports
Invoke-Item .\reports\report.html
```

On Linux and macOS, create the environment with `python3 -m venv .venv` and use `.venv/bin/python` and `.venv/bin/endpointguard`. The demo exits with code 1 after writing all three artifacts. Its failing checks are intentional.

Prepare a real check only after confirming authorization for the service.

```powershell
& $eg init checks.yaml
# Edit checks.yaml to use the authorized URL in both locations.
& $eg validate checks.yaml
& $eg run checks.yaml -o reports/health
```

Keep public labels in `name` and opt in to individual public response field names with `report_fields`. Use environment-variable interpolation for request credentials. See [configuration](configuration.md) and the [security model](security.md).
