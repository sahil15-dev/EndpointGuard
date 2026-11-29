import asyncio
import json
from datetime import UTC, datetime
from xml.etree import ElementTree

import httpx
import pytest

from endpointguard.checks import Result, run_checks
from endpointguard.config import Endpoint
from endpointguard.errors import ConfigError
from endpointguard.evidence import Issue
from endpointguard.report import Run, html, junit, render, write_reports
from endpointguard.report_input import load_report


async def resolver(host, port):
    return ["93.184.216.34"]


def test_structural_evidence_and_adversarial_redaction(tmp_path):
    markers = (
        "InstanceMarker",
        "SchemaConstMarker",
        "EnumMarker",
        "PatternMarker",
        "HiddenLabel",
        "OpaqueHeaderMarker",
        "HiddenQueryMarker",
        "PrivateRouteMarker",
        "CookieMarker",
    )
    endpoint = Endpoint(
        "Public check",
        "https://api.example.com/PrivateRouteMarker",
        headers={"X-Custom": "opaque OpaqueHeaderMarker", "Cookie": "id=CookieMarker"},
        query={"page": "HiddenQueryMarker"},
        secret_values=frozenset({"OpaqueHeaderMarker"}),
        report_fields=frozenset({"items", "OpaqueHeaderMarker"}),
        schema={
            "type": "object",
            "properties": {
                "HiddenLabel": {"const": "SchemaConstMarker"},
                "items": {"type": "array", "items": {"enum": ["EnumMarker"]}},
                "OpaqueHeaderMarker": {"pattern": "^PatternMarker$"},
            },
        },
    )
    inputs = {"HiddenLabel": "InstanceMarker", "items": [0], "OpaqueHeaderMarker": "else"}
    results = asyncio.run(
        run_checks(
            [endpoint],
            1,
            resolver=resolver,
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=inputs)),
        )
    )
    exported = [issue.export() for issue in results[0].issues]
    assert [(issue["path"], issue["keyword"]) for issue in exported] == [
        ("$.*", "const"),
        ("$.*", "pattern"),
        ("$.items[0]", "enum"),
    ]
    assert all(issue["blocking"] and issue["severity"] == "high" for issue in exported)
    run = Run(datetime.now(UTC), results, duration_ms=12)
    write_reports(run, tmp_path)
    for artifact in tmp_path.iterdir():
        contents = artifact.read_text(encoding="utf-8")
        assert not any(marker in contents for marker in markers), artifact.name
    reloaded = load_report(tmp_path / "report.json")
    assert reloaded == run.as_dict()
    assert render(reloaded) == html(run)


def test_schema_violation_limit():
    endpoint = Endpoint("Check", "https://api.example.com", schema={"items": {"type": "integer"}})
    results = asyncio.run(
        run_checks(
            [endpoint],
            1,
            resolver=resolver,
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=["x"] * 20)),
        )
    )
    assert len(results[0].issues) == 7
    assert results[0].issues[-1].message == "Additional schema violations omitted"


def test_saved_v1_report_migration(tmp_path):
    source = tmp_path / "legacy.json"
    source.write_text(
        json.dumps(
            {
                "format": 1,
                "version": "0.1.0",
                "started_at": "2025-01-01T00:00:00+00:00",
                "fail_on_warning": False,
                "endpoints": [
                    {
                        "name": "Legacy",
                        "status": "failed",
                        "samples": 2,
                        "statuses": [200, 200],
                        "p50_ms": 4,
                        "p95_ms": 8,
                        "issues": [{"code": "drift", "message": "SecretMarker"}],
                        "warnings": [],
                        "drift": [
                            {
                                "path": "$.HiddenLabel[]",
                                "breaking": True,
                                "kind": "Types changed (integer to null, string)",
                            }
                        ],
                    }
                ],
            }
        )
    )
    data = load_report(source)
    item = data["endpoints"][0]
    assert item["latencies_ms"] == []
    assert item["drift"][0]["after"] == {
        "types": ["null", "string"],
        "required": None,
        "nullable": True,
    }
    page = render(data)
    assert "summary timings only" in page
    assert "HiddenLabel" not in page and "SecretMarker" not in page


@pytest.mark.parametrize(
    "mutate",
    [
        lambda data: data.update(format=3),
        lambda data: data.update(duration_ms="garbage"),
        lambda data: data.update(started_at="2025-01-01"),
        lambda data: data["endpoints"][0].update(latencies_ms=[-1]),
        lambda data: data["endpoints"][0].update(statuses=[999]),
        lambda data: data["endpoints"][0].update(samples=True),
        lambda data: data["endpoints"][0].update(name="https://example.test/private"),
        lambda data: data["endpoints"][0].update(issues=[{"code": "UnknownMarker"}]),
    ],
)
def test_rejects_malformed_report(tmp_path, mutate):
    source = tmp_path / "malformed.json"
    data = Run(datetime.now(UTC), [Result("Test", 1)]).as_dict()
    mutate(data)
    source.write_text(json.dumps(data))
    with pytest.raises(ConfigError, match="supported") as caught:
        load_report(source)
    assert "UnknownMarker" not in str(caught.value)


def test_escape_and_roundtrip_inert_text(tmp_path):
    name = '日本語 <script>alert("x")</script> &'
    result = Result(
        name,
        1,
        latencies=[1.25],
        statuses=[200],
        warnings=[
            Issue("retry", "A transient failure triggered a retry", blocking=False),
        ],
    )
    run = Run(datetime.now(UTC), [result], fail_on_warning=True)
    serialized = run.as_dict()
    source = tmp_path / "source.json"
    serialized["endpoints"][0]["warnings"][0]["guidance"] = "<img src=RemoteMarker>"
    source.write_text(json.dumps(serialized))
    output = render(load_report(source))
    assert "&lt;script&gt;" in output and "<script>alert" not in output
    assert "RemoteMarker" not in output
    assert ElementTree.fromstring(junit(run)).find("testcase").attrib["name"] == name
    assert "p50" not in output.split('class="plot-name"')[1]
    assert output.count("<circle") == 1


def test_empty_report():
    page = html(Run(datetime.now(UTC), []))
    assert "No endpoint results were recorded" in page
    assert "No completed latency measurements" in page
    assert "No structural changes" in page
