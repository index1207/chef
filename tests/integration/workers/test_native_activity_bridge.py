"""Native work shares physical-workspace maintenance without fake router jobs."""

import json
import threading

import pytest

from chef.health import service
from chef.workers import admission


OWNER = {"runtime": "hermes", "session": "example-session", "mission": "example-mission"}


@pytest.fixture
def projects(tmp_path, monkeypatch):
    monkeypatch.setattr(admission.user_config, "path", lambda: tmp_path / "preferences/config.json")
    monkeypatch.setenv("CHEF_WORKERS_HOME", str(tmp_path / "workers"))
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    return first, second


def test_native_activity_blocks_only_its_project_repair(projects, monkeypatch):
    first, second = projects
    calls = []

    def invoke(spec, project, runtime, action, context):
        calls.append((str(project), action))
        return {"schema": 1, "project": str(project), "status": "stale" if action == "inspect" else "repaired",
                "cacheable": False}

    monkeypatch.setattr(service, "invoke_provider", invoke)
    provider = {"id": "example", "command": [str(first / "example-cli")]}
    with admission.activity(first, "native worker", owner=OWNER):
        assert admission.activity_busy(first)
        assert service.busy(first)
        assert not service.busy(second)
        assert service.provider(provider, str(first), "hermes", repair=True, context={})["status"] == "busy"
        assert service.provider(provider, str(second), "hermes", repair=True, context={})["status"] == "repaired"
    assert not admission.activity_busy(first)
    assert not service.busy(first)
    assert (str(first), "repair") not in calls
    assert (str(second), "repair") in calls
    assert not (first.parent / "workers/registry.json").exists()
    assert not admission.user_config.path().exists()


def test_native_activities_do_not_hold_the_project_lease_for_the_callback(projects):
    first, _ = projects
    entered, release = threading.Event(), threading.Event()
    errors = []

    def run():
        try:
            with admission.activity(first, "another native worker", owner=OWNER):
                entered.set()
                assert release.wait(5)
        except BaseException as error:
            errors.append(error)

    with admission.activity(first, "native worker", owner=OWNER):
        thread = threading.Thread(target=run)
        thread.start()
        try:
            assert entered.wait(5), "a native callback held the admission lease for its lifetime"
            assert len(admission._activities(first)["activities"]) == 2
        finally:
            release.set()
            thread.join(5)
            assert not thread.is_alive()
    assert not errors
    assert not admission.activity_busy(first)


def test_unconfirmed_native_failure_stays_busy_even_when_owner_exits(projects):
    first, _ = projects
    with pytest.raises(RuntimeError, match="completion was not confirmed"):
        with admission.activity(first, "native worker", owner=OWNER):
            raise RuntimeError("completion was not confirmed")
    value = admission._activities(first)
    row = next(iter(value["activities"].values()))
    assert row["status"] == "uncertain"
    assert row["owner"] == OWNER
    row["pid"] = 2147483647
    row["processStart"] = "an-exited-owner"
    admission._activities_path(first).write_text(json.dumps(value), encoding="utf-8")
    assert admission.activity_busy(first), "a dead or reused PID is not native completion proof"
    assert service.busy(first)


def test_native_completion_cannot_remove_a_changed_activity(projects):
    first, _ = projects
    with pytest.raises(ValueError, match="ownership changed"):
        with admission.activity(first, "native worker", owner=OWNER):
            value = admission._activities(first)
            next(iter(value["activities"].values()))["owner"] = {**OWNER, "session": "another-owner"}
            admission._activities_path(first).write_text(json.dumps(value), encoding="utf-8")
    assert admission.activity_busy(first)


def test_native_completion_preserves_an_unrelated_operation_fence(projects):
    first, _ = projects
    with admission.activity(first, "native worker", owner=OWNER):
        admission._operation_path(first).write_text(json.dumps({"schema": 1, "cleanup": None}), encoding="utf-8")
    assert not admission.activity_busy(first)
    assert admission._operation_path(first).is_file()
    with pytest.raises(ValueError, match="cleanup is unconfirmed"):
        with admission.lease(first):
            pytest.fail("an unresolved operation fence was ignored")


def test_activity_capacity_failure_preserves_existing_readable_records(projects, monkeypatch):
    first, _ = projects
    with admission.activity(first, "native worker", owner=OWNER):
        before = admission._activities_path(first).read_bytes()
        monkeypatch.setattr(admission, "ACTIVITY_BYTES", len(before) + 10)
        with pytest.raises(ValueError, match="size limit"):
            with admission.activity(first, "another native worker", owner=OWNER):
                pytest.fail("a native callback started without its durable activity")
        assert admission._activities_path(first).read_bytes() == before
        assert admission.activity_busy(first)
    assert not admission.activity_busy(first)


@pytest.mark.parametrize("value", ["[]", '{"schema":1,"activities":{"not-a-token":{}}}'])
def test_invalid_native_activity_records_fail_closed(projects, value):
    first, _ = projects
    path = admission._activities_path(first)
    path.parent.mkdir(parents=True)
    path.write_text(value, encoding="utf-8")
    with pytest.raises(ValueError, match="native activit"):
        admission.activity_busy(first)
