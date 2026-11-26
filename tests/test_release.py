import json
import os
import subprocess
import sys
from datetime import UTC, datetime

import pytest

from endpointguard.checks import Result, apply_drift
from endpointguard.config import ConfigError
from endpointguard.drift import Shape, load_baseline
from endpointguard.report import Run, render
from endpointguard.report_input import load_report


def observed(payload):
    shape = Shape()
    shape.observe(payload, set())
    return shape


def test_bounded_preview_keeps_breaking_verdict(tmp_path):
    old = {"zz": 1}
    new = {f"field{index:03}": index for index in range(101)}
    result = Result("Check", 1, shape=observed(new))
    apply_drift(result, {"Check": observed(old).encode()}, "Check")
    assert len(result.changes) == 100
    assert result.drift_count == 102
    assert result.breaking_count == 1 and result.failed
    assert result.warnings[0].code == "drift_limit"
    source = tmp_path / "saved.json"
    source.write_text(json.dumps(Run(datetime.now(UTC), [result]).as_dict()))
    assert "Showing 100 of 102 changes" in render(load_report(source))


def test_legacy_baseline_still_compares(tmp_path):
    baseline = tmp_path / "legacy.json"
    baseline.write_text("""{"format":1,"endpoints":{"Check":{
      "types":["object"],"fields":{"id":{"required":true,"shape":{
      "types":["integer","null"],"fields":{},"items":null}}},"items":null}}}""")
    result = Result("Check", 1, shape=observed({"id": 42}), public_fields=frozenset({"id"}))
    apply_drift(result, load_baseline(baseline), "Check")
    assert [(change.path, change.category) for change in result.changes] == [("$.id", "nullable")]
    assert result.changes[0].before.nullable and not result.changes[0].after.nullable


def test_cli_exit_writes_no_traceback_for_legacy_encoding(tmp_path):
    run = subprocess.run(
        [sys.executable, "-m", "endpointguard.cli", "demo", "-o", str(tmp_path)],
        env={**os.environ, "PYTHONIOENCODING": "cp949"},
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert run.returncode == 1
    assert not run.stderr
    assert b"Schema drift" in run.stdout and b"intentionally fail" in run.stdout
    assert json.loads((tmp_path / "report.json").read_bytes())["failed"] == 5


def test_inconsistent_v2_percentiles_rejected(tmp_path):
    source = tmp_path / "source.json"
    result = Result("Check", 2, latencies=[10, 20], statuses=[200, 200])
    raw = Run(datetime.now(UTC), [result]).as_dict()
    raw["endpoints"][0]["p95_ms"] = 100
    source.write_text(json.dumps(raw))
    with pytest.raises(ConfigError, match="supported"):
        load_report(source)
