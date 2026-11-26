import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from .errors import ConfigError as ConfigError
from .paths import read_file

ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z_0-9]*)\}")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}")
FIELD = re.compile(r"[A-Za-z_][A-Za-z_0-9-]{0,63}")
SENSITIVE = re.compile(r"token|secret|password|credential|authorization|api.?key|cookie", re.I)
HEADER = re.compile(r"[!#$%&'*+.^_\x60|~0-9A-Za-z-]+")
FORBIDDEN_HEADERS = {
    "host",
    "connection",
    "transfer-encoding",
    "content-length",
    "upgrade",
    "proxy-authorization",
    "proxy-connection",
}


class ConfigLoader(yaml.SafeLoader):
    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        keys: set[str] = set()
        for key, _ in node.value:
            if (
                not isinstance(key, yaml.ScalarNode)
                or key.tag != "tag:yaml.org,2002:str"
                or key.value in keys
            ):
                raise ConfigError("YAML mapping keys must be unique strings")
            keys.add(key.value)
        return super().construct_mapping(node, deep=deep)


@dataclass(frozen=True)
class Freshness:
    pointer: str
    max_age_seconds: float


@dataclass(frozen=True)
class Endpoint:
    name: str
    url: str = field(repr=False)
    method: str = "GET"
    headers: dict[str, str] = field(default_factory=dict, repr=False)
    query: dict[str, str] = field(default_factory=dict, repr=False)
    timeout: float = 5
    expected_status: int = 200
    latency_limit_ms: float | None = None
    samples: int = 1
    retries: int = 0
    schema: dict[str, Any] | bool | None = field(default=None, repr=False)
    required_headers: tuple[str, ...] = ()
    freshness: Freshness | None = None
    report_fields: frozenset[str] = frozenset()
    secret_values: frozenset[str] = field(default_factory=frozenset, repr=False)


def mapping(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ConfigError("expected a mapping with string keys")
    return value


def fields(data: dict[str, Any], allowed: set[str]) -> None:
    if data.keys() - allowed:
        raise ConfigError("contains an unknown field")


def interpolate(value: str, secrets: set[str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match[1]
        if name not in os.environ:
            raise ConfigError("a referenced environment variable is unset")
        resolved = os.environ[name]
        if resolved:
            secrets.add(resolved)
        return resolved

    return ENV.sub(replace, value)


def strings(value: Any, secrets: set[str], *, headers: bool = False) -> dict[str, str]:
    result: dict[str, str] = {}
    for key, item in mapping(value).items():
        if not isinstance(item, (str, int, float, bool)):
            raise ConfigError("headers and query parameters require scalar values")
        resolved = interpolate(str(item), secrets)
        if headers and (
            not HEADER.fullmatch(key)
            or key.lower() in FORBIDDEN_HEADERS
            or any(not 32 <= ord(char) <= 126 for char in resolved)
            or resolved != resolved.strip()
        ):
            raise ConfigError("invalid or reserved request header")
        result[key] = resolved
    return result


def number(
    data: dict[str, Any],
    key: str,
    default: float,
    low: float,
    high: float,
) -> float:
    value = data.get(key, default)
    if type(value) not in (int, float) or not low <= value <= high:
        raise ConfigError(f"{key} must be a number between {low:g} and {high:g}")
    return float(value)


def integer(data: dict[str, Any], key: str, default: int, low: int, high: int) -> int:
    value = data.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise ConfigError(f"{key} must be an integer between {low} and {high}")
    return value


def checked_url(value: Any) -> str:
    if not isinstance(value, str):
        raise ConfigError("url and allowlist entries must be strings")
    try:
        url = httpx.URL(value)
    except (ValueError, httpx.InvalidURL):
        raise ConfigError("invalid endpoint URL") from None
    if (
        url.scheme not in {"http", "https"}
        or not url.host
        or (url.port is not None and not 1 <= url.port <= 65535)
        or url.userinfo
        or "#" in value
        or any(ord(char) < 33 for char in value)
    ):
        raise ConfigError("use an absolute HTTP(S) URL without user info or a fragment")
    return str(url)


def freshness_rule(value: Any) -> Freshness:
    data = mapping(value)
    fields(data, {"pointer", "max_age_seconds"})
    pointer = data.get("pointer")
    if (
        not isinstance(pointer, str)
        or (pointer != "" and not pointer.startswith("/"))
        or re.search(r"~(?![01])", pointer)
    ):
        raise ConfigError("freshness.pointer must be a JSON Pointer")
    return Freshness(pointer, number(data, "max_age_seconds", -1, 0, 31536000))


def validate_schema(schema: Any) -> None:
    if not isinstance(schema, (bool, dict)):
        raise ConfigError("schema must be a JSON Schema mapping or boolean")
    pending = [schema]
    seen: set[int] = set()
    while pending:
        node = pending.pop()
        if not isinstance(node, (dict, list)):
            continue
        if id(node) in seen:
            raise ConfigError("schema must be a JSON tree without YAML aliases")
        seen.add(id(node))
        if isinstance(node, dict):
            for key in ("$ref", "$dynamicRef"):
                if key in node and (
                    not isinstance(node[key], str) or not node[key].startswith("#")
                ):
                    raise ConfigError("schema references must stay inside the document")
            if "$schema" in node and node["$schema"] != (
                "https://json-schema.org/draft/2020-12/schema"
            ):
                raise ConfigError("schema must use Draft 2020-12")
            pending.extend(node.values())
        else:
            pending.extend(node)
    try:
        Draft202012Validator.check_schema(schema)
    except (SchemaError, TypeError, RecursionError):
        raise ConfigError("invalid Draft 2020-12 schema") from None


def endpoint(value: Any, allowlist: set[str]) -> Endpoint:
    data = mapping(value)
    fields(data, set(Endpoint.__dataclass_fields__) - {"secret_values"})
    name = data.get("name")
    if not isinstance(name, str) or not LABEL.fullmatch(name):
        raise ConfigError("name must be a plain label of 1 to 64 characters")
    url = checked_url(data.get("url"))
    if url not in allowlist:
        raise ConfigError("url must be explicitly listed in allowlist")
    method = data.get("method", "GET")
    if method not in ("GET", "HEAD"):
        raise ConfigError("method must be GET or HEAD")
    schema = data.get("schema")
    freshness = freshness_rule(data["freshness"]) if "freshness" in data else None
    if "schema" in data:
        validate_schema(schema)
    if method == "HEAD" and (schema is not None or freshness is not None):
        raise ConfigError("HEAD cannot validate response bodies")
    required = data.get("required_headers", [])
    if not isinstance(required, list) or any(
        not isinstance(item, str) or not HEADER.fullmatch(item) for item in required
    ):
        raise ConfigError("required_headers must be a list of header names")
    public = data.get("report_fields", [])
    if (
        not isinstance(public, list)
        or len(public) > 100
        or any(
            not isinstance(item, str) or not FIELD.fullmatch(item) or SENSITIVE.search(item)
            for item in public
        )
    ):
        raise ConfigError("report_fields must list up to 100 public field names")
    secrets: set[str] = set()
    headers = strings(data.get("headers", {}), secrets, headers=True)
    query = strings(data.get("query", {}), secrets)
    return Endpoint(
        name=name,
        url=url,
        method=method,
        headers=headers,
        query=query,
        timeout=number(data, "timeout", 5, 0.1, 30),
        expected_status=integer(data, "expected_status", 200, 100, 599),
        latency_limit_ms=(
            number(data, "latency_limit_ms", 0, 1, 30000) if "latency_limit_ms" in data else None
        ),
        samples=integer(data, "samples", 1, 1, 20),
        retries=integer(data, "retries", 0, 0, 3),
        schema=schema,
        required_headers=tuple(required),
        freshness=freshness,
        report_fields=frozenset(public),
        secret_values=frozenset(secrets),
    )


def load_config(path: Path) -> list[Endpoint]:
    try:
        data = mapping(yaml.load(read_file(path, 1_048_576), Loader=ConfigLoader))
    except (OSError, UnicodeError, yaml.YAMLError, RecursionError):
        raise ConfigError("could not read configuration as YAML") from None
    fields(data, {"allowlist", "endpoints"})
    allowed = data.get("allowlist")
    items = data.get("endpoints")
    if not isinstance(allowed, list) or not allowed:
        raise ConfigError("allowlist must be a nonempty list of authorized URLs")
    if not isinstance(items, list) or not 1 <= len(items) <= 100:
        raise ConfigError("endpoints must contain 1 to 100 entries")
    allowlist = {checked_url(url) for url in allowed}
    result = []
    names: set[str] = set()
    for index, item in enumerate(items, 1):
        try:
            entry = endpoint(item, allowlist)
            if entry.name in names:
                raise ConfigError("endpoint names must be unique")
        except ConfigError as exc:
            raise ConfigError(f"Endpoint {index}: {exc}") from None
        names.add(entry.name)
        result.append(entry)
    return result
