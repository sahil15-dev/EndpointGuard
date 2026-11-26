import asyncio
import ipaddress
import json
import math
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from itertools import islice
from ssl import SSLContext
from time import perf_counter
from typing import Any

import httpx
from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.exceptions import Unresolvable

from .config import Endpoint
from .drift import Change, Shape, compare
from .evidence import (
    MAX_DRIFT_DETAILS,
    MAX_SCHEMA_ERRORS,
    SCHEMA_RULES,
    Issue,
    json_type,
    safe_path,
    schema_issue,
)

MAX_BODY = 1_048_576
RETRY_STATUS = {408, 429, 500, 502, 503, 504}
PUBLIC_IPV6 = ipaddress.IPv6Network("2000::/3")


class DestinationError(ValueError):
    pass


class BodyLimitError(ValueError):
    pass


def percentile(latencies: list[float], fraction: float) -> float | None:
    if not latencies:
        return None
    ordered = sorted(latencies)
    position = (len(ordered) - 1) * fraction
    left, right = math.floor(position), math.ceil(position)
    return round(ordered[left] + (ordered[right] - ordered[left]) * (position - left), 3)


@dataclass
class Result:
    name: str
    samples: int
    latencies: list[float] = field(default_factory=list)
    statuses: list[int] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    shape: Shape = field(default_factory=Shape, repr=False)
    budget_ms: float | None = None
    drift_count: int = 0
    breaking_count: int = 0
    public_fields: frozenset[str] = field(default_factory=frozenset, repr=False)

    @property
    def failed(self) -> bool:
        return bool(self.issues)

    def percentile(self, fraction: float) -> float | None:
        return percentile(self.latencies, fraction)


Resolver = Callable[[str, int], Awaitable[list[str]]]


async def resolve(host: str, port: int) -> list[str]:
    records = await asyncio.get_running_loop().getaddrinfo(
        host,
        port,
        type=socket.SOCK_STREAM,
        proto=socket.IPPROTO_TCP,
    )
    return list(dict.fromkeys(str(record[4][0]) for record in records))


async def destination(
    url: httpx.URL,
    resolver: Resolver,
    demo_origin: tuple[str, int] | None,
) -> httpx.URL:
    port = url.port or (443 if url.scheme == "https" else 80)
    if demo_origin == (url.host, port) and url.scheme == "http" and url.host == "127.0.0.1":
        return url
    try:
        addresses = [ipaddress.ip_address(item) for item in await resolver(url.host, port)]
    except ValueError:
        raise DestinationError from None
    if not addresses or any(
        not ip.is_global
        or ip.is_multicast
        or ip.is_reserved
        or (
            isinstance(ip, ipaddress.IPv6Address)
            and (
                ip not in PUBLIC_IPV6
                or ip.scope_id is not None
                or ip.sixtofour is not None
                or ip.teredo is not None
            )
        )
        for ip in addresses
    ):
        raise DestinationError
    # Connect to the validated address, keeping the original HTTP authority and TLS name.
    return url.copy_with(host=str(addresses[0]))


def pointer_get(data: Any, pointer: str) -> Any:
    for part in pointer.split("/")[1:]:
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(data, dict):
            data = data[key]
        elif (
            isinstance(data, list)
            and key.isascii()
            and key.isdigit()
            and (key == "0" or not key.startswith("0"))
        ):
            data = data[int(key)]
        else:
            raise ValueError
    return data


def is_fresh(data: Any, pointer: str, maximum_age: float, now: datetime) -> bool:
    try:
        value = pointer_get(data, pointer)
        if not isinstance(value, str):
            return False
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.tzinfo is not None and 0 <= (now - stamp).total_seconds() <= maximum_age
    except (KeyError, ValueError, IndexError, OverflowError):
        return False


def json_constant(value: str) -> Any:
    raise ValueError


def inspect_body(
    body: bytes,
    endpoint: Endpoint,
    result: Result,
    secrets: set[str],
    now: datetime,
    sample_index: int,
) -> None:
    try:
        data = json.loads(body, parse_constant=json_constant)
    except (ValueError, RecursionError):
        if endpoint.schema is not None or endpoint.freshness is not None:
            result.issues.append(Issue("json", "Response body is not valid JSON"))
        return
    if endpoint.schema is not None:
        try:
            validator = Draft202012Validator(endpoint.schema, registry=Registry())
            evidence = []
            for error in islice(validator.iter_errors(data), MAX_SCHEMA_ERRORS + 1):
                keyword = error.validator if error.validator in SCHEMA_RULES else "schema"
                path = safe_path(error.absolute_path, result.public_fields)
                evidence.append(
                    replace(
                        schema_issue(
                            keyword, path, json_type(error.instance), error.validator_value
                        ),
                        sample=sample_index,
                    )
                )
            result.issues.extend(
                sorted(
                    evidence[:MAX_SCHEMA_ERRORS],
                    key=lambda issue: (issue.path or "", issue.keyword or "", issue.actual or ""),
                )
            )
            if len(evidence) > MAX_SCHEMA_ERRORS:
                result.issues.append(Issue("schema", "Additional schema violations omitted"))
        except (Unresolvable, RecursionError, TypeError, ValueError):
            result.issues.append(Issue("schema", "Configured JSON Schema could not be evaluated"))
    rule = endpoint.freshness
    if rule and not is_fresh(data, rule.pointer, rule.max_age_seconds, now):
        parts = (part.replace("~1", "/").replace("~0", "~") for part in rule.pointer.split("/")[1:])
        result.issues.append(
            Issue(
                "freshness",
                "Timestamp is stale, missing, future, or invalid",
                path=safe_path(parts, result.public_fields),
                expected=f"Timezone-aware timestamp at most {rule.max_age_seconds:g} seconds old",
                actual="No timestamp meeting the freshness condition",
                sample=sample_index,
            )
        )
    try:
        sample = Shape()
        sample.observe(data, secrets)
        # Commit only after the sample fits within the shape depth limit.
        result.shape.observe(data, secrets)
    except RecursionError:
        result.issues.append(Issue("shape", "JSON nesting exceeds the supported depth"))


async def request(
    endpoint: Endpoint,
    resolver: Resolver,
    demo_origin: tuple[str, int] | None,
    transport: httpx.AsyncBaseTransport | None,
    verify: SSLContext | bool,
) -> tuple[int, httpx.Headers, bytes, float]:
    url = httpx.URL(endpoint.url)
    async with asyncio.timeout(endpoint.timeout):
        address = await destination(url, resolver, demo_origin)
        async with httpx.AsyncClient(
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=endpoint.timeout,
            verify=verify,
        ) as client:
            headers = httpx.Headers(endpoint.headers)
            headers["Host"] = url.netloc.decode("ascii")
            headers["Accept-Encoding"] = "identity"
            request_url = address.copy_merge_params(endpoint.query) if endpoint.query else address
            start = perf_counter()
            async with client.stream(
                endpoint.method,
                request_url,
                headers=headers,
                extensions={"sni_hostname": url.raw_host.decode("ascii")},
            ) as response:
                body = bytearray()
                if endpoint.method == "GET" and response.status_code == endpoint.expected_status:
                    if response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise BodyLimitError
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_BODY:
                            raise BodyLimitError
                return (
                    response.status_code,
                    response.headers,
                    bytes(body),
                    (perf_counter() - start) * 1000,
                )


async def check(
    endpoint: Endpoint,
    resolver: Resolver,
    demo_origin: tuple[str, int] | None,
    transport: httpx.AsyncBaseTransport | None,
    verify: SSLContext | bool,
    secrets: set[str],
    baseline: dict[str, Any] | None,
) -> Result:
    name = endpoint.name if not any(secret in endpoint.name for secret in secrets) else "[redacted]"
    public_fields = frozenset(
        name for name in endpoint.report_fields if not any(secret in name for secret in secrets)
    )
    result = Result(
        name, endpoint.samples, budget_ms=endpoint.latency_limit_ms, public_fields=public_fields
    )
    for sample_index in range(1, endpoint.samples + 1):
        for attempt in range(endpoint.retries + 1):
            retry = False
            try:
                status, headers, body, latency = await request(
                    endpoint,
                    resolver,
                    demo_origin,
                    transport,
                    verify,
                )
                retry = status != endpoint.expected_status and status in RETRY_STATUS
                issue = None
            except DestinationError:
                issue = Issue(
                    "destination", "Destination did not resolve exclusively to public IPs"
                )
            except (TimeoutError, httpx.TimeoutException):
                issue = Issue("timeout", "Request exceeded its timeout")
                retry = True
            except (OSError, httpx.RequestError):
                issue = Issue("connection", "Could not complete the HTTP request")
                retry = True
            except BodyLimitError:
                issue = Issue("body_limit", "Response is compressed or exceeds 1 MiB")
            if not retry or attempt == endpoint.retries:
                break
            result.warnings.append(
                Issue(
                    "retry",
                    "A transient failure triggered a retry",
                    blocking=False,
                    sample=sample_index,
                )
            )
            await asyncio.sleep(0.1 * 2**attempt)
        if issue is not None:
            result.issues.append(issue)
            continue
        result.statuses.append(status)
        result.latencies.append(latency)
        if status != endpoint.expected_status:
            result.issues.append(
                Issue(
                    "status",
                    f"Expected HTTP {endpoint.expected_status}, received HTTP {status}",
                    expected=f"HTTP {endpoint.expected_status}",
                    actual=f"HTTP {status}",
                    sample=sample_index,
                )
            )
            continue
        missing = sum(header not in headers for header in endpoint.required_headers)
        if missing:
            result.issues.append(Issue("headers", f"{missing} required response header(s) missing"))
        if endpoint.method == "GET":
            inspect_body(body, endpoint, result, secrets, datetime.now(UTC), sample_index)
    p95 = result.percentile(0.95)
    if (
        p95 is not None
        and endpoint.latency_limit_ms is not None
        and p95 > endpoint.latency_limit_ms
    ):
        metric = "p95" if len(result.latencies) > 1 else "Latency"
        result.issues.append(
            Issue(
                "latency",
                f"{metric} exceeded {endpoint.latency_limit_ms:g} ms",
                expected=f"At most {endpoint.latency_limit_ms:g} ms",
                actual=f"{p95:g} ms",
            )
        )
    if baseline is not None and endpoint.method == "GET":
        apply_drift(result, baseline, endpoint.name)
    return result


def apply_drift(result: Result, baseline: dict[str, Any], name: str) -> None:
    if not result.shape.types:
        result.issues.append(Issue("drift", "No JSON response available for baseline comparison"))
    elif name not in baseline:
        result.warnings.append(
            Issue(
                "baseline_missing",
                "Endpoint is missing from baseline",
                blocking=False,
            )
        )
    else:
        for change in compare(
            baseline[name],
            result.shape.encode(),
            public_fields=result.public_fields,
        ):
            result.drift_count += 1
            result.breaking_count += change.breaking
            if len(result.changes) < MAX_DRIFT_DETAILS:
                result.changes.append(change)
        if result.breaking_count:
            result.issues.append(Issue("drift", "Potentially breaking response-shape drift"))
        elif result.drift_count:
            result.warnings.append(
                Issue(
                    "drift",
                    "Nonbreaking response-shape drift",
                    blocking=False,
                )
            )
        if result.drift_count > len(result.changes):
            result.warnings.append(
                Issue(
                    "drift_limit",
                    "Additional drift details omitted",
                    blocking=False,
                )
            )


async def run_checks(
    endpoints: list[Endpoint],
    concurrency: int,
    *,
    baseline: dict[str, Any] | None = None,
    demo_origin: tuple[str, int] | None = None,
    resolver: Resolver = resolve,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[Result]:
    semaphore = asyncio.Semaphore(concurrency)
    secrets = {
        value
        for endpoint in endpoints
        for value in (
            *endpoint.headers.values(),
            *endpoint.query.values(),
            *httpx.URL(endpoint.url).params.values(),
            *endpoint.secret_values,
        )
        if value
    }
    secrets.update(
        value.split(" ", 1)[1]
        for endpoint in endpoints
        for key, value in endpoint.headers.items()
        if key.lower() == "authorization" and value.partition(" ")[2]
    )
    # Building a CA store is synchronous. Share it without sharing cross-origin sockets.
    verify = httpx.create_ssl_context(trust_env=False) if transport is None else True

    async def run_one(endpoint: Endpoint) -> Result:
        async with semaphore:
            return await check(
                endpoint, resolver, demo_origin, transport, verify, secrets, baseline
            )

    return await asyncio.gather(*(run_one(endpoint) for endpoint in endpoints))
