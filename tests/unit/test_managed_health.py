"""Generation activation preserves user changes and recovers interrupted writes."""

import json

import pytest

from chef.health import managed


def test_inspect_is_read_only_and_repair_is_idempotent(tmp_path):
    directory, output = tmp_path / "state", tmp_path / "generated.txt"
    first = managed.reconcile(directory, "example", {output: b"one"})
    assert first["status"] == "stale"
    assert not directory.exists() and not output.exists()
    assert managed.reconcile(directory, "example", {output: b"one"}, repair=True)["status"] == "repaired"
    assert managed.reconcile(directory, "example", {output: b"one"}, repair=True)["status"] == "healthy"
    output.unlink()
    assert managed.reconcile(directory, "example", {output: b"one"}, repair=True)["status"] == "repaired"


def test_corrupt_baseline_and_metadata_collisions_are_rejected(tmp_path):
    directory, output = tmp_path / "state", tmp_path / "output"
    with pytest.raises(ValueError, match="metadata"):
        managed.reconcile(directory, "example", {directory / "manifest.json": b"foreign"}, repair=True)
    assert not directory.exists()
    managed.reconcile(directory, "example", {output: b"owned"}, repair=True)
    path = directory / "manifest.json"
    baseline = json.loads(path.read_bytes())
    baseline["files"][str(output)]["sha256"] = "incorrect"
    path.write_bytes(managed.json_bytes(baseline))
    with pytest.raises(managed.Conflict, match="checksum"):
        managed.reconcile(directory, "example", {output: b"new"}, repair=True)
    assert output.read_bytes() == b"owned"


def test_user_override_survives_unrelated_source_updates(tmp_path):
    directory, output = tmp_path / "state", tmp_path / "generated.json"
    old = {"managed": {"version": 1}, "user": {"grade": "basic"}}
    options = {"repair": True, "editable": {str(output): ["user"]}, "managed": {str(output): ["managed"]}}
    managed.reconcile(directory, "example", {output: managed.json_bytes(old)}, **options)
    actual = {"managed": {"version": 1}, "user": {"grade": "custom"}}
    output.write_bytes(managed.json_bytes(actual))
    new = {"managed": {"version": 2}, "user": {"grade": "basic"}}
    result = managed.reconcile(directory, "example", {output: managed.json_bytes(new)}, **options)
    assert result["status"] == "repaired"
    assert json.loads(output.read_bytes()) == {"managed": {"version": 2}, "user": {"grade": "custom"}}
    assert managed.reconcile(directory, "example", {output: managed.json_bytes(new)}, **options)["status"] == "healthy"
    conflict = {"managed": {"version": 3}, "user": {"grade": "source-change"}}
    assert managed.reconcile(directory, "example", {output: managed.json_bytes(conflict)}, **options)["status"] == "conflict"
    assert json.loads(output.read_bytes())["user"]["grade"] == "custom"


def test_unknown_edits_and_foreign_owner_are_not_overwritten(tmp_path):
    directory, output = tmp_path / "state", tmp_path / "generated.txt"
    output.write_bytes(b"user file")
    assert managed.reconcile(directory, "example", {output: b"generated"}, repair=True)["status"] == "conflict"
    managed.reconcile(directory, "example", {output: b"user file"}, repair=True)
    output.write_bytes(b"edited")
    assert managed.reconcile(directory, "example", {output: b"generated"}, repair=True)["status"] == "conflict"
    with pytest.raises(managed.Conflict, match="owner"):
        managed.reconcile(directory, "foreign", {output: b"generated"}, repair=True)
    assert output.read_bytes() == b"edited"


def test_validation_failure_rolls_back_every_file(tmp_path):
    directory, one, two = tmp_path / "state", tmp_path / "one", tmp_path / "two"
    managed.reconcile(directory, "example", {one: b"old", two: b"old"}, repair=True)
    calls = []

    def validate(outputs):
        calls.append(True)
        if len(calls) == 2:
            raise ValueError("injected post-write failure")

    with pytest.raises(ValueError, match="injected"):
        managed.reconcile(directory, "example", {one: b"new", two: b"new"}, repair=True, validate=validate)
    assert one.read_bytes() == two.read_bytes() == b"old"
    assert not (directory / "transaction.json").exists()


def test_killed_writer_is_recovered_before_next_repair(tmp_path, monkeypatch):
    directory, one, two = tmp_path / "state", tmp_path / "one", tmp_path / "two"
    managed.reconcile(directory, "example", {one: b"old", two: b"old"}, repair=True)
    original = managed.replace

    def interrupt(path, data, expected):
        if path == two and data == b"new":
            raise SystemExit("simulated stop")
        return original(path, data, expected)

    # A real terminated process cannot execute the exception handler.
    with monkeypatch.context() as patch:
        patch.setattr(managed, "replace", interrupt)
        patch.setattr(managed, "recover", lambda *_: None)
        with pytest.raises(SystemExit):
            managed.reconcile(directory, "example", {one: b"new", two: b"new"}, repair=True)
    assert (directory / "transaction.json").exists()
    assert managed.reconcile(directory, "example", {one: b"new", two: b"new"}, repair=True)["status"] == "repaired"
    assert one.read_bytes() == two.read_bytes() == b"new"


def test_concurrent_edit_between_plan_and_write_is_preserved(tmp_path):
    directory, output = tmp_path / "state", tmp_path / "output"
    managed.reconcile(directory, "example", {output: b"old"}, repair=True)

    def concurrent(_):
        output.write_bytes(b"concurrent")

    result = managed.reconcile(directory, "example", {output: b"new"}, repair=True, validate=concurrent)
    assert result["status"] == "conflict"
    assert output.read_bytes() == b"concurrent"


def test_owned_removal_is_recoverable_and_unowned_removal_conflicts(tmp_path):
    directory, output = tmp_path / "state", tmp_path / "output"
    managed.reconcile(directory, "example", {output: b"old"}, repair=True)
    assert managed.reconcile(directory, "example", {output: None}, repair=True)["status"] == "repaired"
    assert not output.exists()
    output.write_bytes(b"user")
    assert managed.reconcile(directory, "example", {output: None}, repair=True)["status"] == "conflict"


def test_legacy_hash_is_enrolled_without_discarding_current_state(tmp_path):
    directory, output = tmp_path / "state", tmp_path / "output"
    output.write_bytes(b"old")
    result = managed.reconcile(directory, "example", {output: b"new"}, repair=True,
                               legacy={str(output): managed.digest(b"old")})
    assert result["status"] == "repaired" and output.read_bytes() == b"new"
