import pytest

from endpointguard.config import ConfigError
from endpointguard.drift import Shape, compare, load_baseline, save_baseline


def observed(*samples):
    shape = Shape()
    for sample in samples:
        shape.observe(sample, {"privateValue"})
    return shape.encode()


def test_nested_array_optional_and_nullable_changes():
    before = observed({"items": [{"id": 4, "meta": {"active": True}, "retired": 3}]})
    after = observed(
        {
            "items": [
                {"id": None, "meta": {"active": False}, "added": "new"},
                {"id": 2, "meta": {}},
            ]
        }
    )
    changes = {(item.path, item.kind): item.breaking for item in compare(before, after)}
    assert changes == {
        ("$.items[].id", "Types changed (integer to integer, null)"): True,
        ("$.items[].meta.active", "Field became optional"): True,
        ("$.items[].retired", "Field removed"): True,
        ("$.items[].added", "Field added"): False,
    }
    assert not compare(observed([]), observed([{"id": 1}]))


def test_shape_omits_secrets_and_values():
    shape = observed({"api_key": "abc", "privateValue": 1, "id": "secret-value"})
    assert list(shape["fields"]) == ["id"]
    assert "secret-value" not in str(shape)


def test_baseline_approval_and_invalid_files(tmp_path):
    path = tmp_path / "checks.baseline.json"
    initial = {"Endpoint": observed({"x": 1})}
    replacement = {"Endpoint": observed({"x": None})}
    save_baseline(path, initial, approve=False)
    with pytest.raises(ConfigError, match="--approve"):
        save_baseline(path, replacement, approve=False)
    assert load_baseline(path) == initial
    save_baseline(path, replacement, approve=True)
    assert load_baseline(path) == replacement
    path.write_text('{"format": 1, "endpoints": {"Endpoint": {"types": [3]}}}')
    with pytest.raises(ConfigError, match="baseline"):
        load_baseline(path)
    with pytest.raises(ConfigError, match="write"):
        save_baseline(tmp_path / "missing" / "file.json", initial, approve=False)


def test_no_overwrite_if_created_during_capture(tmp_path, monkeypatch):
    path = tmp_path / "baseline.json"
    original = type(path).hardlink_to

    def concurrent_write(target, temp):
        target.write_text("approved by another writer")
        original(target, temp)

    monkeypatch.setattr(type(path), "hardlink_to", concurrent_write)
    with pytest.raises(ConfigError, match="--approve"):
        save_baseline(path, {"Check": observed(3)}, approve=False)
    assert path.read_text() == "approved by another writer"
    assert list(tmp_path.iterdir()) == [path]
