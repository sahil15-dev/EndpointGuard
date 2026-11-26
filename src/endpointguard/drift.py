import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import FIELD, LABEL, SENSITIVE, ConfigError
from .evidence import JSON_TYPES, json_type, safe_path
from .paths import read_file, write_file


@dataclass
class Shape:
    types: set[str] = field(default_factory=set)
    objects: int = 0
    fields: dict[str, tuple[int, "Shape"]] = field(default_factory=dict)
    items: "Shape | None" = None

    def observe(self, value: Any, secrets: set[str], depth: int = 0) -> None:
        if depth > 64:
            raise RecursionError
        if isinstance(value, dict):
            self.types.add("object")
            self.objects += 1
            for key, item in value.items():
                if (
                    not FIELD.fullmatch(key)
                    or SENSITIVE.search(key)
                    or any(secret in key for secret in secrets)
                ):
                    continue
                count, child = self.fields.get(key, (0, Shape()))
                child.observe(item, secrets, depth + 1)
                self.fields[key] = (count + 1, child)
        elif isinstance(value, list):
            self.types.add("array")
            if value and self.items is None:
                self.items = Shape()
            if self.items is not None:
                for item in value:
                    self.items.observe(item, secrets, depth + 1)
        else:
            self.types.add(json_type(value))

    def encode(self) -> dict[str, Any]:
        return {
            "types": sorted(self.types),
            "fields": {
                key: {"required": count == self.objects, "shape": child.encode()}
                for key, (count, child) in self.fields.items()
            },
            "items": self.items.encode() if self.items is not None else None,
        }


@dataclass(frozen=True)
class Structure:
    types: tuple[str, ...]
    required: bool | None = None

    @property
    def nullable(self) -> bool:
        return "null" in self.types


CHANGE_KINDS = {
    "added": ("Field added", False),
    "removed": ("Field removed", True),
    "type": ("Types changed", True),
    "required": ("Field became required", False),
    "optional": ("Field became optional", True),
    "nullable": ("Nullability changed", True),
}


@dataclass(frozen=True)
class Change:
    path: str
    category: str
    before: Structure | None = None
    after: Structure | None = None

    @property
    def kind(self) -> str:
        return CHANGE_KINDS[self.category][0]

    @property
    def breaking(self) -> bool:
        return CHANGE_KINDS[self.category][1]


def field_structure(entry: dict[str, Any]) -> Structure:
    return Structure(tuple(sorted(entry["shape"]["types"])), entry["required"])


def compare(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    public_fields: frozenset[str] | None = None,
    parts: tuple[str, ...] = (),
    required: tuple[bool | None, bool | None] = (None, None),
) -> Iterator[Change]:
    if public_fields is None:
        path = "$" + "".join(part if part == "[]" else "." + part for part in parts)
    else:
        path = safe_path(parts, public_fields)
    previous = Structure(tuple(sorted(before["types"])), required[0])
    current = Structure(tuple(sorted(after["types"])), required[1])
    if set(previous.types) - {"null"} != set(current.types) - {"null"}:
        yield Change(path, "type", previous, current)
    if previous.nullable != current.nullable:
        yield Change(path, "nullable", previous, current)
    if required[0] != required[1]:
        yield Change(path, "required" if required[1] else "optional", previous, current)
    if "object" in previous.types and "object" in current.types:
        old, new = before["fields"], after["fields"]
        for key in sorted(old.keys() | new.keys()):
            child = (*parts, key)
            child_path = (
                f"{path}.{key}" if public_fields is None else safe_path(child, public_fields)
            )
            if key not in new:
                yield Change(child_path, "removed", field_structure(old[key]))
            elif key not in old:
                yield Change(child_path, "added", after=field_structure(new[key]))
            else:
                yield from compare(
                    old[key]["shape"],
                    new[key]["shape"],
                    public_fields=public_fields,
                    parts=child,
                    required=(old[key]["required"], new[key]["required"]),
                )
    if before["items"] is not None and after["items"] is not None:
        yield from compare(
            before["items"],
            after["items"],
            public_fields=public_fields,
            parts=(*parts, "[]"),
        )


def valid_shape(node: Any, depth: int = 0) -> bool:
    if depth > 64 or not isinstance(node, dict) or node.keys() != {"types", "fields", "items"}:
        return False
    types, fields, items = node["types"], node["fields"], node["items"]
    return (
        isinstance(types, list)
        and bool(types)
        and all(isinstance(item, str) and item in JSON_TYPES for item in types)
        and isinstance(fields, dict)
        and all(
            FIELD.fullmatch(key)
            and not SENSITIVE.search(key)
            and isinstance(child, dict)
            and child.keys() == {"required", "shape"}
            and type(child["required"]) is bool
            and valid_shape(child["shape"], depth + 1)
            for key, child in fields.items()
        )
        and (items is None or valid_shape(items, depth + 1))
    )


def load_baseline(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(read_file(path, 4_194_304))
        if (
            not isinstance(data, dict)
            or data.get("format") != 1
            or not isinstance(data.get("endpoints"), dict)
            or not all(
                LABEL.fullmatch(name) and valid_shape(shape)
                for name, shape in data["endpoints"].items()
            )
        ):
            raise ValueError
        result: dict[str, Any] = data["endpoints"]
        return result
    except (OSError, ValueError, RecursionError):
        raise ConfigError("could not read a valid EndpointGuard baseline") from None


def save_baseline(path: Path, shapes: dict[str, Any], *, approve: bool) -> None:
    if path.exists() and not approve:
        raise ConfigError("baseline already exists. Use --approve to replace it")
    payload = json.dumps({"format": 1, "endpoints": shapes}, indent=2, sort_keys=True) + "\n"
    if len(payload) > 4_194_304:
        raise ConfigError("baseline exceeds 4 MiB")
    try:
        write_file(path, payload, replace=approve)
    except FileExistsError:
        raise ConfigError("baseline already exists. Use --approve to replace it") from None
    except OSError:
        raise ConfigError("could not write baseline") from None
