import json
import os
from pathlib import Path

import pytest

from chef.workers import context, controller, identity
from chef.workers.store import Store


@pytest.fixture
def live(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    (root / "brief.json").write_text("{}", encoding="utf-8")
    home = (tmp_path / "worker-home").resolve()
    key, token = "a" * 64, "b" * 32
    context_path = tmp_path / "context.json"
    owner = {"runtime": "claude", "session": "owner", "mission": "mission", "unit": "unit",
             "state": str(root / "state"), "files": ["feature.txt"],
             "lease": {"key": key, "token": token, "store": str(home)}}
    data = {"owner": owner, "backend": "codex", "phase": "work", "role": "dev-small", "pid": 42,
            "cwd": str(root), "contextPath": str(context_path), "digest": "impl",
            "cancelPath": str(home / "attempts" / key / token / "cancel.json")}
    request = {"ownerRuntime": "claude", "ownerSession": "owner", "mission": "mission", "unit": "unit",
               "project": str(root), "role": "dev-small", "actualRole": "dev-small", "inputDigest": "input",
               "files": ["feature.txt"], "implementation": "impl", "adapterDigest": controller.digest({}),
               "before": {"brief.json": "c" * 64}, "inputKinds": {"brief.json": "file"}}
    record = {"key": key, "token": token, "status": "running", "pid": 42, "route": {"runtime": "codex"},
              "request": request}
    monkeypatch.setattr(context, "read", lambda: data)
    monkeypatch.setattr(identity, "process_owner_alive", lambda row: True)
    monkeypatch.setattr("chef.workers.admission.known_stores", lambda project: {Path(os.path.normcase(home)): True})
    monkeypatch.setattr(Store, "get", lambda self, candidate, **_: record if candidate == key else None)
    monkeypatch.setattr(controller, "ownership", lambda request: ({}, owner))
    Path(data["cancelPath"]).parent.mkdir(parents=True)
    identity.bind_context(data)
    identity.remember_session(data, "actual-child")
    payload = {"tool_name": "Write", "session_id": "owner", "agent_id": identity.attempt_actor(data),
               "cwd": str(root), "chef_worker_session": "actual-child"}
    return data, record, payload


def test_verified_owner_and_worker_are_distinct(live):
    data, _, payload = live
    result = identity.from_hook({**payload, "ownerRuntime": "grok", "runtime": "claude",
                                 "files": ["spoofed.txt"]}, runtime="codex")
    assert result["ownerRuntime"] == "claude"
    assert result["runtime"] == "codex"
    assert result["workerSession"] == "actual-child"
    assert result["inputs"] == {"brief.json": "c" * 64}
    assert result["files"] == ["feature.txt"]
    assert data["owner"]["lease"]["token"] not in str(result)


@pytest.mark.parametrize("field,value", [("session_id", "other"), ("agent_id", "other"),
                                           ("chef_worker_session", "other")])
def test_altered_hook_identity_is_denied(live, field, value):
    _, _, payload = live
    with pytest.raises(ValueError):
        identity.from_hook({**payload, field: value})


def test_revoked_or_replaced_reservation_has_no_authority(live):
    data, record, payload = live
    record["status"] = "completed"
    with pytest.raises(ValueError, match="reservation expired"):
        identity.from_hook(payload)
    record["status"] = "running"
    with pytest.raises(ValueError, match="session changed"):
        identity.remember_session(data, "new-child")
    data["owner"]["files"] = ["forged.txt"]
    with pytest.raises(ValueError, match="scope differs"):
        identity.from_hook(payload)


def test_frozen_brief_cannot_disappear_from_project_authority(live):
    data, _, payload = live
    Path(data["cwd"], "brief.json").unlink()
    assert identity.from_hook(payload)["inputs"] == {"brief.json": "c" * 64}


def test_native_startup_requires_the_running_reservation_before_recording(live):
    data, record, _ = live
    marker = Path(data["contextPath"]).parent / identity.SESSION_FILE
    marker.unlink()
    start = {"hook_event_name": "SessionStart", "session_id": "native-worker", "cwd": data["cwd"]}
    record["status"] = "completed"
    with pytest.raises(ValueError, match="reservation expired"):
        context.normalize(start, "codex")
    assert not marker.exists()
    record["status"] = "running"
    assert context.normalize(start, "codex")["chef_worker_session"] == "native-worker"
    with pytest.raises(ValueError, match="session changed"):
        context.normalize({**start, "session_id": "different-worker"}, "codex")
    assert identity.observed_session(data) == "native-worker"


def test_worker_cannot_issue_a_supervisor_phase(live, monkeypatch):
    _, _, payload = live
    monkeypatch.setattr(identity.os, "getppid", lambda: 41)
    args = {**payload, "tool_name": "ChefWorkerPrepare", "tool_input": {}}
    with pytest.raises(ValueError, match="directly from the worker supervisor"):
        identity.from_hook(args)
    monkeypatch.setattr(identity.os, "getppid", lambda: 42)
    assert identity.from_hook(args)["supervisorOperation"] == "ChefWorkerPrepare"


def test_worker_cannot_point_at_a_copy_of_the_registered_hook_context(tmp_path, monkeypatch):
    original = tmp_path / "context.json"
    copy = tmp_path / "copied.json"
    copy.write_text(json.dumps({"owner": {"lease": {"key": "lease"}}, "contextPath": str(original)}),
                    encoding="utf-8")
    monkeypatch.setenv(context.ENV, str(copy))
    with pytest.raises(ValueError, match="different file than the live registration"):
        context.read()
