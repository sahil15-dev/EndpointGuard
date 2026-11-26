from pathlib import Path

import pytest
import yaml

from endpointguard.config import ConfigError, load_config

URL = "https://api.example.com/health"


def config_file(tmp_path: Path, **changes: object) -> Path:
    data = {"allowlist": [URL], "endpoints": [{"name": "API", "url": URL, **changes}]}
    path = tmp_path / "checks.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_valid_config(tmp_path, monkeypatch):
    monkeypatch.setenv("API_SECRET", "demo-value")
    path = config_file(
        tmp_path,
        headers={"Authorization": "Bearer ${API_SECRET}"},
        query={"q": 1},
        samples=3,
        retries=2,
        required_headers=["Content-Type"],
        schema={"type": "object"},
        freshness={"pointer": "/a~1b", "max_age_seconds": 10},
    )
    entry = load_config(path)[0]
    assert entry.name == "API"
    assert entry.headers["Authorization"] == "Bearer demo-value"
    assert entry.query == {"q": "1"}
    assert entry.freshness.pointer == "/a~1b"
    assert "demo-value" not in repr(entry)


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"url": "https://other.example.com"}, "allowlist"),
        ({"url": "ftp://api.example.com"}, "HTTP"),
        ({"url": "https://me:secret@api.example.com"}, "user info"),
        ({"url": "https://api.example.com/#frag"}, "fragment"),
        ({"url": []}, "strings"),
        ({"name": "bad [label]"}, "name"),
        ({"method": "POST"}, "GET or HEAD"),
        ({"method": "HEAD", "schema": False}, "HEAD"),
        ({"schema": {"type": "wrong"}}, "Draft 2020-12"),
        ({"schema": {"$ref": "https://example.com/schema"}}, "inside"),
        ({"schema": {"$schema": "draft7"}}, "Draft 2020-12"),
        ({"schema": []}, "JSON Schema"),
        ({"schema": None}, "JSON Schema"),
        ({"freshness": {"pointer": "timestamp"}}, "JSON Pointer"),
        ({"freshness": {"pointer": "/bad~2"}}, "JSON Pointer"),
        ({"freshness": {"pointer": "/timestamp"}}, "max_age_seconds"),
        ({"headers": {"Host": "elsewhere"}}, "header"),
        ({"headers": {"X-Test": "a\r\nb"}}, "header"),
        ({"query": {"bad": []}}, "scalar"),
        ({"required_headers": ["bad header"]}, "required_headers"),
        ({"timeout": ".5"}, "timeout"),
        ({"samples": True}, "samples"),
        ({"retries": 5}, "retries"),
        ({"expected_status": 999}, "expected_status"),
        ({"unknown": False}, "unknown"),
    ],
)
def test_invalid_endpoint(tmp_path, changes, message):
    with pytest.raises(ConfigError, match=message):
        load_config(config_file(tmp_path, **changes))


@pytest.mark.parametrize(
    "text, message",
    [
        ("[", "YAML"),
        ("[]", "mapping"),
        ("endpoints: []", "allowlist"),
        ("allowlist: [https://example.com]\nendpoints: []", "endpoints"),
        ("unexpected: 1", "unknown"),
    ],
)
def test_invalid_file(tmp_path, text, message):
    path = tmp_path / "checks.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_config(path)


def test_duplicate_and_unset_environment(tmp_path, monkeypatch):
    path = config_file(tmp_path)
    data = yaml.safe_load(path.read_text())
    data["endpoints"] *= 2
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ConfigError, match="unique"):
        load_config(path)
    monkeypatch.delenv("ENDPOINTGUARD_ABSENT", raising=False)
    with pytest.raises(ConfigError, match="unset") as error:
        load_config(config_file(tmp_path, headers={"X-Key": "${ENDPOINTGUARD_ABSENT}"}))
    assert "ENDPOINTGUARD_ABSENT" not in str(error.value)
