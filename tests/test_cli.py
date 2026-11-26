import json
from xml.etree import ElementTree

import httpx
from typer.testing import CliRunner

from endpointguard import __version__, cli
from endpointguard.checks import run_checks

runner = CliRunner()


def invoke(*args):
    result = runner.invoke(cli.app, list(map(str, args)), color=False)
    if result.exception and not isinstance(result.exception, SystemExit):
        raise result.exception
    return result


def setup_check(tmp_path, monkeypatch):
    config = tmp_path / "checks.yaml"
    config.write_text(
        """allowlist: [https://api.example.com/check]
endpoints:
  - name: Check
    url: https://api.example.com/check
    retries: 1
    report_fields: [id, added]
    headers:
      Authorization: Bearer ${ENDPOINTGUARD_TEST_TOKEN}
    query:
      key: ${ENDPOINTGUARD_TEST_TOKEN}
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("ENDPOINTGUARD_TEST_TOKEN", "dummyPrivateToken")
    state = {"status": [200], "body": {"id": 1}}

    async def resolver(host, port):
        return ["93.184.216.34"]

    def handler(request):
        return httpx.Response(state["status"].pop(0), json=state["body"])

    async def fake(entries, concurrency, **kwargs):
        return await run_checks(
            entries,
            concurrency,
            resolver=resolver,
            transport=httpx.MockTransport(handler),
            **kwargs,
        )

    monkeypatch.setattr(cli, "run_checks", fake)
    return config, state


def test_help_version_and_bad_usage(tmp_path):
    for command in ("help", "--help"):
        result = invoke(command)
        assert result.exit_code == 0 and "baseline" in result.output
    assert invoke("version").output.strip() == __version__
    assert invoke("blah").exit_code == 2
    assert invoke().exit_code == 2
    assert invoke("run", "unused", "--concurrency", 30).exit_code == 2
    assert invoke("run", tmp_path / "missing.yaml").exit_code == 2


def test_run_capture_and_warning_policy(tmp_path, monkeypatch):
    config, state = setup_check(tmp_path, monkeypatch)
    baseline = tmp_path / "baseline.json"
    reports = tmp_path / "reports"
    assert invoke("baseline", config, "-o", baseline).exit_code == 0
    assert invoke("baseline", config, "-o", baseline).exit_code == 2
    assert invoke("run", config, "--endpoint", "Unknown").exit_code == 2
    state["body"] = {"id": 1, "added": True, "dummyPrivateToken": "sensitive"}
    state["status"] = [503, 200]
    result = invoke("run", config, "--baseline", baseline, "-o", reports, "--fail-on-warning")
    assert result.exit_code == 1
    assert "dummyPrivateToken" not in result.output
    for report in reports.iterdir():
        text = report.read_text(encoding="utf-8")
        assert "dummyPrivateToken" not in text
        assert "Authorization" not in text
        assert "sensitive" not in text
    report = json.loads((reports / "report.json").read_text())
    assert report["failed"] == 1
    assert report["endpoints"][0]["drift"][0]["path"] == "$.added"
    assert ElementTree.parse(reports / "report.xml").getroot().attrib["failures"] == "1"
    assert "<svg" in (reports / "report.html").read_text(encoding="utf-8")
    state["status"] = [200]
    assert invoke("baseline", config, "-o", baseline, "--approve").exit_code == 0
    state["status"] = [200]
    assert invoke("run", config, "--baseline", baseline, "-o", reports).exit_code == 0


def test_capture_failed_response(tmp_path, monkeypatch):
    config, state = setup_check(tmp_path, monkeypatch)
    state["status"] = [404]
    baseline = tmp_path / "baseline.json"
    assert invoke("baseline", config, "-o", baseline).exit_code == 1
    assert not baseline.exists()


def test_invalid_report_destination(tmp_path, monkeypatch):
    config, _ = setup_check(tmp_path, monkeypatch)
    assert invoke("run", config, "-o", config).exit_code == 2


def test_local_demo(tmp_path):
    result = invoke("demo", "-o", tmp_path)
    assert result.exit_code == 1
    report = json.loads((tmp_path / "report.json").read_text())
    assert (report["passed"], report["failed"]) == (2, 5)
    by_name = {entry["name"]: entry for entry in report["endpoints"]}
    expected = {
        "Slow": "latency",
        "Broken contract": "schema",
        "Stale timestamp": "freshness",
        "HTTP error": "status",
        "Schema drift": "drift",
    }
    for name, code in expected.items():
        assert [issue["code"] for issue in by_name[name]["issues"]] == [code]
    assert by_name["Flaky"]["warnings"][0]["code"] == "retry"
    assert ElementTree.parse(tmp_path / "report.xml").getroot().attrib["failures"] == "5"
