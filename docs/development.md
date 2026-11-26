# Development and verification

Use a project-local environment. The commands below work in Windows PowerShell. On macOS or Linux, substitute `.venv/bin/python` and `.venv/bin/endpointguard`.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m mypy
.\.venv\Scripts\python.exe -m pytest --cov=endpointguard --cov-report=term-missing --cov-fail-under=85
```

Normal tests use HTTPX mocks and a restricted localhost server. CI exercises Python 3.11–3.13 on Windows and Ubuntu. The manual Local demo workflow verifies the expected intentional failures and uploads HTML, JSON, and JUnit reports.

## Reproduce the screenshots

Run from the repository root on Windows with Google Chrome installed. The browser script creates one isolated temporary profile under `reports` and removes it on exit. Pass `-Chrome PATH` if Chrome is installed in a different location.

```powershell
.\.venv\Scripts\endpointguard.exe demo -o reports
if ($LASTEXITCODE -ne 1) { throw 'Unexpected demo exit code' }
.\.venv\Scripts\python.exe scripts/visual-fixtures.py
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\capture-report.ps1
```

The script checks filters, sorting, panel controls, theme switching, keyboard focus, 360px layout, empty and large runs, Unicode, inert markup, and the no-script fallback. It saves overview and focused demo images under `assets` and a mobile fixture screenshot under `reports/visual`. Recreated screenshots show the timings from the new run.

## Verify a release build

```powershell
.\.venv\Scripts\python.exe -m pip install build
.\.venv\Scripts\python.exe -m build
python -m venv reports/release-venv
.\reports\release-venv\Scripts\python.exe -m pip install .\dist\endpointguard-0.2.0-py3-none-any.whl
.\reports\release-venv\Scripts\endpointguard.exe demo -o reports/release
```

Inspect both archives for expected files. The wheel contains the runtime templates, styles, script, and mark. The package needs no frontend toolchain or hosted service.

The Dockerfile uses an unprivileged runtime. Enable a Linux container engine and use `docker build -t endpointguard .`. Run `docker run --rm endpointguard --help` to smoke test the entry point.
