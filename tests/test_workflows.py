import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_cli import invoke, setup_check

from endpointguard import cli
from endpointguard.errors import ConfigError
from endpointguard.paths import local_path, read_file
from endpointguard.report import Run


def test_init_and_validate_are_offline(tmp_path, monkeypatch):
    def no_network(*args, **kwargs):
        pytest.fail("offline command attempted a request")

    monkeypatch.setattr(cli, "run_checks", no_network)
    path = tmp_path / "starter.yaml"
    assert invoke("init", path).exit_code == 0
    assert invoke("validate", path).exit_code == 0
    original = path.read_bytes()
    assert invoke("init", path).exit_code == 2
    assert path.read_bytes() == original
    path.write_text("allowlist: []\nallowlist: []\n")
    assert "unique strings" in invoke("validate", path).output


def test_preview_and_diff_preserve_the_baseline(tmp_path, monkeypatch):
    config, state = setup_check(tmp_path, monkeypatch)
    approved = tmp_path / "approved.json"
    assert invoke("baseline", config, "-o", approved).exit_code == 0
    original = approved.read_bytes()
    state["body"] = {"id": "text"}
    state["status"] = [200]
    preview = invoke("baseline", config, "-o", approved, "--preview")
    assert preview.exit_code == 0 and "Types changed" in preview.output
    state["status"] = [200]
    assert invoke("diff", config, "--baseline", approved, "-o", tmp_path / "out").exit_code == 1
    assert approved.read_bytes() == original
    state["status"] = [200]
    assert invoke("baseline", config, "-o", approved, "--approve").exit_code == 0
    assert approved.read_bytes() != original


def test_report_command_is_offline_and_preserves_source(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "run_checks", lambda *args, **kwargs: pytest.fail("network access"))
    source = tmp_path / "report.html"
    data = Run(datetime.now(UTC), []).as_dict()
    source.write_text(json.dumps(data))
    result = invoke("report", source, "-o", tmp_path)
    assert result.exit_code == 2
    assert json.loads(source.read_text()) == data
    out = tmp_path / "view"
    assert invoke("report", source, "-o", out).exit_code == 0
    assert "API check report" in (out / "report.html").read_text(encoding="utf-8")
    source.write_text("[")
    assert invoke("report", source, "-o", out).exit_code == 2


@pytest.mark.parametrize(
    "name",
    [
        "CON.yaml",
        "aux",
        "stuff/NUL.json",
        "file:stream",
        "bad?.json",
        "trailing.",
        "//host/share/file",
        r"\\.\pipe\name",
    ],
)
def test_rejects_reserved_or_network_paths(name):
    with pytest.raises(ConfigError):
        local_path(Path(name))


def test_output_cannot_replace_configuration(tmp_path, monkeypatch):
    source, _ = setup_check(tmp_path, monkeypatch)
    config = source.rename(tmp_path / "report.json")
    original = config.read_bytes()
    monkeypatch.setattr(cli, "run_checks", lambda *args, **kwargs: pytest.fail("network access"))
    result = invoke("run", config, "-o", tmp_path)
    assert result.exit_code == 2 and "preserves the input files" in result.output
    assert invoke("baseline", config, "-o", config, "--approve").exit_code == 2
    assert config.read_bytes() == original


def test_limits_and_regular_files(tmp_path):
    with pytest.raises(ConfigError, match="regular file"):
        read_file(tmp_path, 5)
    path = tmp_path / "large.txt"
    path.write_text("too long")
    with pytest.raises(ConfigError, match="size limit"):
        read_file(path, 4)
