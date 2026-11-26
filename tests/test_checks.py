import asyncio
from datetime import UTC, datetime

import httpx
import pytest

from endpointguard import checks, demo
from endpointguard.checks import Result, is_fresh, run_checks
from endpointguard.config import Endpoint, Freshness
from endpointguard.drift import Shape

URL = "https://api.example.com/check"


async def public(host, port):
    return ["93.184.216.34"]


def run(handler, **endpoint_fields):
    return asyncio.run(
        run_checks(
            [Endpoint("Check", URL, **endpoint_fields)],
            1,
            transport=httpx.MockTransport(handler),
            resolver=public,
        )
    )[0]


def test_request_contract_and_pinning():
    def handler(request):
        assert request.url.host == "93.184.216.34"
        assert request.headers["host"] == "api.example.com"
        assert request.extensions["sni_hostname"] == "api.example.com"
        assert request.url.params["page"] == "1"
        assert request.headers["Authorization"] == "Bearer demo-value"
        return httpx.Response(200, json={"id": 3}, headers={"X-Required": "yes"})

    result = run(
        handler,
        query={"page": "1"},
        headers={"Authorization": "Bearer demo-value"},
        schema={"type": "object", "required": ["id"]},
        required_headers=("X-Required",),
    )
    assert not result.failed and result.statuses == [200]
    assert result.percentile(0.95) >= 0


def test_schema_document_references():
    schema = {"$defs": {"value": {"type": "integer"}}, "$ref": "#/$defs/value"}
    assert not run(lambda request: httpx.Response(200, json=3), schema=schema).failed
    bad = run(
        lambda request: httpx.Response(200, json=3),
        schema={"$ref": "#/$defs/unknown"},
    )
    assert bad.issues[0].message == "Configured JSON Schema could not be evaluated"


def test_authorization_credential_is_omitted_from_shape():
    result = run(
        lambda request: httpx.Response(200, json={"demoValue": "secret", "id": 3}),
        headers={"Authorization": "Bearer demoValue"},
    )
    assert set(result.shape.fields) == {"id"}


@pytest.mark.parametrize("status, code", [(404, "status"), (200, "headers"), (302, "status")])
def test_status_headers_redirect(status, code):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status, headers={"Location": "http://127.0.0.1/"})

    result = run(handler, required_headers=("X-Missing",), retries=2)
    assert [issue.code for issue in result.issues] == [code]
    assert len(calls) == 1


@pytest.mark.parametrize(
    "addresses",
    [
        [],
        ["127.0.0.1"],
        ["93.184.216.34", "10.1.0.2"],
        ["169.254.169.254"],
        ["::1"],
        ["::ffff:93.184.216.34"],
        ["224.0.0.1"],
        ["64:ff9b::a00:1"],
    ],
)
def test_rejects_unsafe_addresses(addresses):
    async def resolver(host, port):
        return addresses

    def handler(request):
        pytest.fail("unexpected connection")

    result = asyncio.run(
        run_checks(
            [Endpoint("Check", URL)],
            1,
            resolver=resolver,
            transport=httpx.MockTransport(handler),
        )
    )[0]
    assert result.issues[0].code == "destination"


@pytest.mark.parametrize(
    "exception, code",
    [(httpx.ConnectError, "connection"), (httpx.ReadTimeout, "timeout")],
)
def test_transport_errors_and_retries(exception, code):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        raise exception("Bearer demo-value", request=request)

    result = run(handler, retries=1)
    assert calls == 2
    assert result.issues[0].code == code
    assert result.warnings[0].code == "retry"
    assert "demo-value" not in repr(result)


def test_timeout_bounds_whole_attempt():
    async def handler(request):
        await asyncio.sleep(5)
        raise AssertionError("expected cancellation")

    assert run(handler, timeout=0.1).issues[0].code == "timeout"


def test_recovers_after_retry():
    responses = iter([503, 200])
    result = run(lambda request: httpx.Response(next(responses)), retries=1)
    assert not result.failed
    assert result.statuses == [200]
    assert len(result.warnings) == 1


@pytest.mark.parametrize(
    "body, code",
    [
        (b"invalid", "json"),
        (b'{"value": "secret-value"}', "schema"),
        (b'{"value": NaN}', "json"),
        (b"x" * (1024**2 + 1), "body_limit"),
    ],
)
def test_invalid_contract(body, code):
    result = run(
        lambda request: httpx.Response(200, content=body),
        schema={"properties": {"value": {"type": "integer"}}},
    )
    assert result.issues[0].code == code
    assert "secret-value" not in repr(result)


def test_compressed_response():
    result = run(
        lambda request: httpx.Response(
            200,
            headers={"Content-Encoding": "unsupported"},
            content=b"sample",
        )
    )
    assert result.issues[0].code == "body_limit"


def test_head_ignores_body():
    def handler(request):
        assert request.method == "HEAD"
        return httpx.Response(204, content=b"invalid")

    assert not run(handler, method="HEAD", expected_status=204).failed


def test_percentiles():
    result = Result("Check", 4)
    assert result.percentile(0.95) is None
    result.latencies[:] = [30, 0, 20, 10]
    assert result.percentile(0.5) == 15
    assert result.percentile(0.95) == 28.5


@pytest.mark.parametrize(
    "value, expected",
    [
        ("2020-01-01T00:00:00Z", True),
        ("2019-12-31T23:59:00+00:00", False),
        ("2020-01-01T00:00:01+00:00", False),
        ("2020-01-01T00:00:00", False),
        (0, False),
        ("bad", False),
    ],
)
def test_freshness(value, expected):
    now = datetime(2020, 1, 1, tzinfo=UTC)
    assert is_fresh({"a/b": [value]}, "/a~1b/0", 5, now) is expected
    assert not is_fresh({}, "/missing", 5, now)


def test_stale_response():
    result = run(
        lambda request: httpx.Response(
            200,
            json={"time": "2000-01-01T00:00:00Z"},
        ),
        freshness=Freshness("/time", 10),
    )
    assert result.issues[0].code == "freshness"


@pytest.mark.parametrize(
    "payload, code",
    [
        ({"x": 1, "added": True}, "drift"),
        ({"x": "one"}, "drift"),
        (None, "drift"),
    ],
)
def test_drift_against_baseline(payload, code):
    shape = Shape()
    shape.observe({"x": 1}, set())
    result = asyncio.run(
        run_checks(
            [Endpoint("Check", URL)],
            1,
            baseline={"Check": shape.encode()},
            resolver=public,
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
        )
    )[0]
    if payload == {"x": 1, "added": True}:
        assert not result.failed and result.warnings[0].code == code
    else:
        assert result.failed and result.issues[0].code == code


def test_concurrency_is_bounded():
    current = peak = 0

    async def handler(request):
        nonlocal current, peak
        current += 1
        peak = max(current, peak)
        await asyncio.sleep(0.01)
        current -= 1
        return httpx.Response(200)

    entries = [Endpoint(f"Check {index}", URL) for index in range(5)]
    results = asyncio.run(
        run_checks(
            entries,
            2,
            transport=httpx.MockTransport(handler),
            resolver=public,
        )
    )
    assert peak == 2
    assert [result.name for result in results] == [entry.name for entry in entries]


def test_actual_loopback_transport_ignores_environment(monkeypatch):
    for variable in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"]:
        monkeypatch.setenv(variable, "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("SSL_CERT_FILE", "unavailable-ca.pem")
    with demo.server() as (_, origin):
        entries = demo.endpoints(origin)[:1]
        allowed = asyncio.run(run_checks(entries, 1, demo_origin=origin))
        denied = asyncio.run(run_checks(entries, 1))
    assert allowed[0].statuses == [200]
    assert denied[0].issues[0].code == "destination"


def test_response_duration_uses_measured_clock(monkeypatch):
    readings = iter([10.0, 10.025])
    monkeypatch.setattr(checks, "perf_counter", lambda: next(readings))
    result = run(lambda request: httpx.Response(200), latency_limit_ms=20)
    assert result.latencies == pytest.approx([25])
    assert result.issues[0].message == "Latency exceeded 20 ms"


@pytest.mark.parametrize("address", ["unexpected", "2606:4700::1111%2", "2001:db8::1"])
def test_unexpected_dns_addresses_are_blocked(address):
    async def resolver(host, port):
        return [address]

    result = asyncio.run(
        run_checks(
            [Endpoint("Check", URL)],
            1,
            resolver=resolver,
            transport=httpx.MockTransport(lambda _: pytest.fail("should not connect")),
        )
    )
    assert result[0].issues[0].export()["severity"] == "critical"


def test_public_ipv6_retains_authority():
    async def resolver(host, port):
        return ["2606:4700::1111"]

    def handler(request):
        assert request.url.host == "2606:4700::1111"
        assert request.headers["host"] == "api.example.com"
        assert request.extensions["sni_hostname"] == "api.example.com"
        return httpx.Response(200)

    result = asyncio.run(
        run_checks(
            [Endpoint("Check", URL)],
            1,
            resolver=resolver,
            transport=httpx.MockTransport(handler),
        )
    )
    assert not result[0].failed
