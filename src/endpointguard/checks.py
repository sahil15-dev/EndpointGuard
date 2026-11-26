import asyncio
import ipaddress
import json
import math
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import perf_counter
from typing import Any

import httpx
from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.exceptions import Unresolvable

from .config import Endpoint
from .drift import Change, Shape, compare

MAX_BODY = 1_048_576
RETRY_STATUS = {408, 429, 500, 502, 503, 504}
PUBLIC_IPV6 = ipaddress.IPv6Network("2000::/3")


class DestinationError(ValueError):
    pass


class BodyLimitError(ValueError):
    pass


@dataclass(frozen=True)
class Issue:
    code: str
    message: str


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

    @property
    def failed(self) -> bool:
        return bool(self.issues)

    def percentile(self, fraction: float) -> float | None:
        if not self.latencies:
            return None
        ordered = sorted(self.latencies)
        position = (len(ordered) - 1) * fraction
        left, right = math.floor(position), math.ceil(position)
        return round(ordered[left] + (ordered[right] - ordered[left]) * (position - left), 3)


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
    addresses = [ipaddress.ip_address(item) for item in await resolver(url.host, port)]
    if not addresses or any(
        not ip.is_global
        or ip.is_multicast
        or ip.is_reserved
        or (
            isinstance(ip, ipaddress.IPv6Address)
            and (ip not in PUBLIC_IPV6 or ip.sixtofour is not None or ip.teredo is not None)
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
            if not validator.is_valid(data):
                result.issues.append(
                    Issue("schema", "Response violates the configured JSON Schema")
                )
        except (Unresolvable, RecursionError, TypeError, ValueError):
            result.issues.append(Issue("schema", "Configured JSON Schema could not be evaluated"))
    rule = endpoint.freshness
    if rule and not is_fresh(data, rule.pointer, rule.max_age_seconds, now):
        result.issues.append(Issue("freshness", "Timestamp is stale, missing, future, or invalid"))
    try:
        sample = Shape()
        sample.observe(data, secrets)
        # Commit only after the sample fits within the shape depth limit.
        sample.encode()
        result.shape.observe(data, secrets)
    except RecursionError:
        result.issues.append(Issue("shape", "JSON nesting exceeds the supported depth"))


async def request(
    endpoint: Endpoint,
    resolver: Resolver,
    demo_origin: tuple[str, int] | None,
    transport: httpx.AsyncBaseTransport | None,
) -> tuple[int, httpx.Headers, bytes, float]:
    url = httpx.URL(endpoint.url)
    async with asyncio.timeout(endpoint.timeout):
        address = await destination(url, resolver, demo_origin)
        async with httpx.AsyncClient(
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=endpoint.timeout,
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
    secrets: set[str],
    baseline: dict[str, Any] | None,
) -> Result:
    name = endpoint.name if not any(secret in endpoint.name for secret in secrets) else "[redacted]"
    result = Result(name, endpoint.samples)
    for _ in range(endpoint.samples):
        for attempt in range(endpoint.retries + 1):
            retry = False
            try:
                status, headers, body, latency = await request(
                    endpoint,
                    resolver,
                    demo_origin,
                    transport,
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
            result.warnings.append(Issue("retry", "A transient failure triggered a retry"))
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
                )
            )
            continue
        missing = sum(header not in headers for header in endpoint.required_headers)
        if missing:
            result.issues.append(Issue("headers", f"{missing} required response header(s) missing"))
        if endpoint.method == "GET":
            inspect_body(body, endpoint, result, secrets, datetime.now(UTC))
    p95 = result.percentile(0.95)
    if (
        p95 is not None
        and endpoint.latency_limit_ms is not None
        and p95 > endpoint.latency_limit_ms
    ):
        result.issues.append(Issue("latency", f"p95 exceeded {endpoint.latency_limit_ms:g} ms"))
    if baseline is not None and endpoint.method == "GET":
        apply_drift(result, baseline, endpoint.name, secrets=secrets)
    return result


def apply_drift(
    result: Result, baseline: dict[str, Any], name: str, *, secrets: set[str] | None = None
) -> None:
    if not result.shape.types:
        result.issues.append(Issue("drift", "No JSON response available for baseline comparison"))
    elif name not in baseline:
        result.warnings.append(Issue("baseline_missing", "Endpoint is missing from baseline"))
    else:
        result.changes = compare(baseline[name], result.shape.encode())
        if secrets:
            result.changes = [
                Change("[redacted]", change.kind, change.breaking)
                if any(secret in change.path for secret in secrets)
                else change
                for change in result.changes
            ]
        if any(change.breaking for change in result.changes):
            result.issues.append(Issue("drift", "Potentially breaking response-shape drift"))
        elif result.changes:
            result.warnings.append(Issue("drift", "Nonbreaking response-shape drift"))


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
        )
        if value
    }
    secrets.update(
        value.split(" ", 1)[1]
        for endpoint in endpoints
        for key, value in endpoint.headers.items()
        if key.lower() == "authorization" and value.partition(" ")[2]
    )

    async def run_one(endpoint: Endpoint) -> Result:
        async with semaphore:
            return await check(endpoint, resolver, demo_origin, transport, secrets, baseline)

    return await asyncio.gather(*(run_one(endpoint) for endpoint in endpoints))
