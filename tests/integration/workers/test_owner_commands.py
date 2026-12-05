"""Compatibility owner actions consume native authorization at execution."""

import json
import sys
from pathlib import Path

import pytest

from chef.guards import mission
from chef.infrastructure import user_config
from chef.locations import PLUGIN_ROOT
from chef.mission import owner_commands, state
from chef.workers import cli, context, controller
from chef.workers import review_results
from tests.support import open_mission


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(user_config, "path", lambda: tmp_path / "user/config.json")
    monkeypatch.setenv("CHEF_WORKERS_HOME", str(tmp_path / "workers"))
    monkeypatch.delenv("CHEF_WORKER_CONTEXT", raising=False)
    monkeypatch.delenv("CHEF_HERMES_WORKER", raising=False)
    root, _, _ = open_mission(tmp_path, monkeypatch)
    return root


def set_active(root, runtime, session="s1"):
    (root / "state/ACTIVE").write_text(json.dumps({"id": "m1", "session": session, "runtime": runtime}),
                                      encoding="utf-8")


def payload(root, runtime, argv, *, path=None, session="s1", call="call-test", **extra):
    cli_path = path or PLUGIN_ROOT / "chef_cli.py"
    cmd = f'"{Path(sys.executable).as_posix()}" "{cli_path.as_posix()}" ' + " ".join(argv)
    return {"cwd": str(root), "han_runtime": runtime, "session_id": session, "tool_use_id": call,
            "tool_name": "Bash", "tool_input": {"command": cmd}, **extra}


def job(request, **extra):
    return {"key": "a" * 64, "token": "b" * 32, "request": request, "status": "completed", **extra}


@pytest.mark.parametrize("runtime", ["claude", "codex", "grok"])
@pytest.mark.parametrize("action", ["run", "dispatch"])
def test_saved_unit_requires_one_native_receipt(project, runtime, action, monkeypatch, capsys):
    set_active(project, runtime)
    launches = []

    def launch(request, *, store):
        launches.append(request)
        return job(request)

    monkeypatch.setattr(controller, "dispatch", launch)
    monkeypatch.setattr(controller, "status", lambda *a, **kw: job(launches[-1]))
    args = [action, "M1", "--role", "researcher", "--runtime", runtime, "--session", "s1",
            "--request-id", "saved-unit"]
    call = payload(project, runtime, ["worker", *args])

    assert cli.main(args) == 1
    assert launches == []
    assert not mission.decide(call).deny
    capsys.readouterr()
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["token"] == "b" * 32
    # A duplicate event for the same native call doesn't replay a spent receipt.
    assert not mission.decide(call).deny
    assert cli.main(args) == 1
    assert len(launches) == 1


def test_foreign_owner_and_changed_active_are_rejected(project):
    set_active(project, "claude")
    args = ["run", "M1", "--role", "researcher", "--runtime", "claude", "--session", "s1",
            "--request-id", "saved-unit"]
    foreign = payload(project, "claude", ["worker", *args], session="foreign")
    assert "ACTIVE session" in mission.decide(foreign).deny
    actual = payload(project, "claude", ["worker", *args])
    assert not mission.decide(actual).deny
    set_active(project, "claude", session="foreign")
    with pytest.raises(ValueError, match="no longer matches"):
        owner_commands.consume("worker", args, project=str(project), mission="m1", runtime="claude", session="s1")


def test_existing_json_request_form_also_uses_native_owner(project, monkeypatch):
    set_active(project, "grok")
    launches = []

    def launch(request, *, store):
        launches.append(request)
        return job(request)

    monkeypatch.setattr(controller, "dispatch", launch)
    config = project / "request.json"
    config.write_text(json.dumps({"project": str(project), "mission": "m1", "unit": "M1",
                                  "ownerRuntime": "grok", "ownerSession": "s1", "requestId": "file-form"}),
                      encoding="utf-8")
    args = ["dispatch", "--request", config.name]
    call = payload(project, "grok", args, path=PLUGIN_ROOT / "worker.py")
    assert cli.main(args) == 1
    assert launches == []
    assert not mission.decide(call).deny
    assert cli.main(args) == 0
    assert {"ownerRuntime": "grok", "ownerSession": "s1"}.items() <= launches[0].items()


def test_unrelated_worker_script_and_compound_shell_do_not_receive_receipts(project):
    set_active(project, "codex")
    foreign = payload(project, "codex", ["run", "M1", "--session", "other"], path=project / "worker.py")
    assert not mission.decide(foreign).deny
    actual = payload(project, "codex", ["worker", "run", "M1", "--session", "s1"])
    actual["tool_input"]["command"] = "echo ready | " + actual["tool_input"]["command"]
    assert not mission.decide(actual).deny
    assert not (user_config.path().parent / "owner-commands").exists()


def test_typed_native_truncation_is_not_authorized(project):
    set_active(project, "grok")
    actual = payload(project, "grok", ["worker", "run", "M1", "--session", "s1"], toolInputTruncated=True)
    assert "complete native tool input" in mission.decide(actual).deny
    assert not (user_config.path().parent / "owner-commands").exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_completed_job_review_is_bound_to_actual_owner(project, monkeypatch, legacy):
    set_active(project, "codex")
    result = project / "review.json"
    result.write_text(json.dumps({"status": "clean", "kind": "unit", "diagnostics": []}), encoding="utf-8")
    collected = []

    def record(*a):
        collected.append(a)
        return result

    monkeypatch.setattr(review_results, "record", record)
    prefix = ["--runtime", "codex"] if legacy else []
    suffix = [] if legacy else ["--runtime", "codex"]
    args = [*prefix, "review", "M1", *suffix, "--job", "a" * 64, "--session", "s1"]
    script_path = owner_commands.STATE_SCRIPTS[1] if legacy else None
    assert state.main(args, unified=not legacy) == 1
    assert collected == []
    assert not mission.decide(payload(project, "codex", args, path=script_path)).deny
    assert state.main(args, unified=not legacy) == 0
    assert state.main(args, unified=not legacy) == 1
    assert len(collected) == 1


def test_nested_mission_state_cli_cannot_write_as_managed_worker(project, monkeypatch):
    set_active(project, "codex")
    path = project / "state/m1/units.tsv"
    before = path.read_bytes()
    monkeypatch.setenv(context.ENV, "managed")
    monkeypatch.setattr(context, "read", lambda: {"role": "dev-small", "owner": {}})
    args = ["unit", "set", "M1", "--goal", "unapproved", "--runtime", "codex"]
    assert state.main(args, unified=True) == 1
    assert state.main([*args[:-1], "hermes"], unified=True) == 1
    assert path.read_bytes() == before
    monkeypatch.delenv(context.ENV)
    assert state.main(args, unified=True) == 0
    assert path.read_bytes() != before


@pytest.mark.parametrize("action", ["status", "wait"])
@pytest.mark.parametrize("details", [False, True])
@pytest.mark.parametrize("finished", [False, True])
def test_worker_reads_never_return_mutation_token(project, monkeypatch, capsys, action, details, finished):
    token = "b" * 32
    record = {**job({}), "status": "running"}
    if finished:
        record.update(status="completed", result={"result": "attempt directory ends in " + token})
    monkeypatch.setattr(controller, action, lambda *a, **kw: record)
    capsys.readouterr()
    assert cli.main([action, "--key", "a" * 64, *(["--details"] if details else [])]) == 0
    output = capsys.readouterr().out
    result = json.loads(output)
    assert "token" not in result and token not in output
    if finished and not details:
        assert token not in Path(result["details"]).read_text(encoding="utf-8")
    elif not finished and not details:
        assert "details" not in result
