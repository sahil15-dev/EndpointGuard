import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from .config import LABEL, ConfigError

TYPES = {"null", "boolean", "integer", "number", "string", "object", "array"}
FIELD = re.compile(r"[A-Za-z_][A-Za-z_0-9-]{0,63}")
SENSITIVE = re.compile(r"token|secret|password|credential|authorization|api.?key", re.I)


@dataclass
class Shape:
    types: set[str] = field(default_factory=set)
    objects: int = 0
    fields: dict[str, tuple[int, "Shape"]] = field(default_factory=dict)
    items: "Shape | None" = None

    def observe(self, value: Any, secrets: set[str]) -> None:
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
                child.observe(item, secrets)
                self.fields[key] = (count + 1, child)
        elif isinstance(value, list):
            self.types.add("array")
            if value and self.items is None:
                self.items = Shape()
            if self.items is not None:
                for item in value:
                    self.items.observe(item, secrets)
        else:
            self.types.add(
                {
                    type(None): "null",
                    bool: "boolean",
                    int: "integer",
                    float: "number",
                    str: "string",
                }[type(value)]
            )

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
class Change:
    path: str
    kind: str
    breaking: bool


def compare(
    before: dict[str, Any],
    after: dict[str, Any],
    path: str = "$",
) -> list[Change]:
    changes = []
    old_types, new_types = set(before["types"]), set(after["types"])
    if old_types != new_types:
        changes.append(
            Change(
                path,
                f"Types changed ({', '.join(sorted(old_types))} to {', '.join(sorted(new_types))})",
                True,
            )
        )
    if "object" in old_types & new_types:
        old, new = before["fields"], after["fields"]
        changes.extend(
            Change(f"{path}.{k}", "Field removed", True) for k in sorted(old - new.keys())
        )
        changes.extend(
            Change(f"{path}.{k}", "Field added", False) for k in sorted(new - old.keys())
        )
        for key in sorted(old.keys() & new.keys()):
            child = f"{path}.{key}"
            if old[key]["required"] != new[key]["required"]:
                required = new[key]["required"]
                changes.append(
                    Change(
                        child,
                        "Field became required" if required else "Field became optional",
                        not required,
                    )
                )
            changes.extend(compare(old[key]["shape"], new[key]["shape"], child))
    if before["items"] is not None and after["items"] is not None:
        changes.extend(compare(before["items"], after["items"], f"{path}[]"))
    return changes


def valid_shape(node: Any) -> bool:
    if not isinstance(node, dict) or node.keys() != {"types", "fields", "items"}:
        return False
    types, fields, items = node["types"], node["fields"], node["items"]
    return (
        isinstance(types, list)
        and bool(types)
        and all(isinstance(item, str) and item in TYPES for item in types)
        and isinstance(fields, dict)
        and all(
            FIELD.fullmatch(key)
            and not SENSITIVE.search(key)
            and isinstance(child, dict)
            and child.keys() == {"required", "shape"}
            and type(child["required"]) is bool
            and valid_shape(child["shape"])
            for key, child in fields.items()
        )
        and (items is None or valid_shape(items))
    )


def load_baseline(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as stream:
            raw = stream.read(4_194_305)
        if len(raw) > 4_194_304:
            raise ValueError
        data = json.loads(raw)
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
    temp = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            delete=False,
        ) as stream:
            temp = Path(stream.name)
            stream.write(payload)
        if approve:
            temp.replace(path)
        else:
            # Linking a complete file fails atomically if someone else created the baseline.
            path.hardlink_to(temp)
    except FileExistsError:
        raise ConfigError("baseline already exists. Use --approve to replace it") from None
    except OSError:
        raise ConfigError("could not write baseline") from None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
