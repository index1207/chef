"""A real host hook admits short commands; protocol files remain Chef-owned."""
import json
import sys
from pathlib import Path

import pytest

from chef.guards import mission, subagents
from chef.guards.commands import readonly
from chef.infrastructure import user_config
from chef.mission.contracts import UNIT_HEADER
from chef.workers import controller, dispatch
from chef.workers.store import Store
from tests.paths import PLUGIN_ROOT
from tests.support import isolate


@pytest.fixture
def project(tmp_path, monkeypatch):
    isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(user_config, "path", lambda: tmp_path / "home/config.json")
    monkeypatch.setenv("CHEF_WORKERS_HOME", str(tmp_path / "workers"))
    monkeypatch.delenv("CHEF_WORKERS_MODE", raising=False)
    root = tmp_path / "orchard"
    folder = root / "state/sample"
    folder.mkdir(parents=True)
    adapter = root / ".claude/orchestrator"
    adapter.mkdir(parents=True)
    (adapter / "adapter.json").write_text(json.dumps({"schema": 1, "paths": {"stateDir": "state"},
        "agents": {"allow": ["chef:*"]}}))
    (folder / "mission.md").write_text("# Fictional orchard mission")
    rows = []
    for unit in ("R1", "R2", "R3"):
        row = dict.fromkeys(UNIT_HEADER, "sample")
        row.update(id=unit, files='["fruit.txt"]', goal="Read the fruit count", timebox="10")
        rows.append("\t".join(row[key] for key in UNIT_HEADER))
    (folder / "units.tsv").write_text("\t".join(UNIT_HEADER) + "\n" + "\n".join(rows) + "\n")
    (root / "fruit.txt").write_text("three apples\n")
    monkeypatch.chdir(root)
    monkeypatch.setattr(controller.backends, "candidates", lambda adapter, cwd, role, **kwargs: [
        {"runtime": "codex", "available": True, "roles": [role], "tools": ["Read", "Grep", "Glob", "Bash"]}])
    launches = []

    def launch(store, job, directory):
        launches.append(job["key"])
        store.finish(job["key"], job["token"], {"ok": True, "result": "three apples"})

    monkeypatch.setattr(controller, "launch_supervisor", launch)
    return root, launches


def host(root, argv, runtime="codex", **extra):
    (root / "state/ACTIVE").write_text(json.dumps({"id": "sample", "session": "owner", "runtime": runtime}))
    command = f'"{sys.executable}" "{PLUGIN_ROOT / "chef_cli.py"}" dispatch ' + " ".join(argv)
    return {"cwd": str(root), "han_runtime": runtime, "session_id": "owner", "tool_use_id": "call-1",
            "tool_name": "Bash", "tool_input": {"command": command}, **extra}


@pytest.mark.parametrize("runtime", ["claude", "codex", "grok"])
def test_three_units_need_only_short_calls_and_repeated_calls_collect(project, runtime, capsys):
    root, launches = project
    for unit in ("R1", "R2", "R3"):
        argv = [unit, "--role", "researcher"]
        payload = host(root, argv, runtime)
        for repeat in range(2):
            assert not mission.decide(payload).deny
            assert dispatch.main(argv) == 0
            output = json.loads(capsys.readouterr().out)
            assert output["unit"] == unit and not {"key", "token", "brief"}.intersection(output)
    assert len(launches) == 3
    assert not list((root / "state/sample").glob("*.json"))
    assert len(Store().list()) == 3


def test_unhooked_foreign_worker_and_expired_commands_cannot_launch(project):
    root, launches = project
    argv = ["R1", "--role", "researcher"]
    with pytest.raises(ValueError, match="host hook"):
        dispatch.execute(argv)
    for extra in ({"session_id": "foreign"}, {"agent_id": "child"}):
        assert mission.decide(host(root, argv, **extra)).deny
    assert "R9" in mission.decide(host(root, ["R9", "--role", "researcher"])).deny
    payload = host(root, argv)
    assert not mission.decide(payload).deny
    path = dispatch.receipt_path(root, dispatch.arguments(argv))
    saved = json.loads(path.read_text())
    path.write_text(json.dumps({**saved, "createdAt": 0}))
    with pytest.raises(ValueError, match="stale"):
        dispatch.execute(argv)
    assert launches == []


def test_owner_and_unit_changes_are_checked_again_before_execution(project):
    root, launches = project
    argv = ["R1", "--role", "researcher"]
    payload = host(root, argv)
    assert not mission.decide(payload).deny
    (root / "state/ACTIVE").write_text('{"id":"sample","session":"other","runtime":"codex"}')
    with pytest.raises(ValueError, match="own"):
        dispatch.execute(argv)
    assert launches == []
    assert not mission.decide(host(root, argv)).deny
    assert dispatch.execute(argv)["status"] == "completed"
    units = root / "state/sample/units.tsv"
    units.write_text(units.read_text().replace("Read the fruit count", "Read another count"))
    assert "brief changed" in mission.decide(payload).deny


def test_explicit_retry_and_status_use_the_saved_unit_handle(project):
    root, launches = project
    base = ["R1", "--role", "researcher"]
    assert not mission.decide(host(root, base)).deny
    first = dispatch.execute(base)
    query = [*base, "--status"]
    assert not mission.decide(host(root, query)).deny
    assert dispatch.execute(query)["key"] == first["key"]
    retry = [*base, "--retry"]
    assert not mission.decide(host(root, retry, tool_use_id="retry-1")).deny
    second = dispatch.execute(retry)
    assert second["key"] != first["key"] and len(launches) == 2
    assert not mission.decide(host(root, retry, tool_use_id="retry-1")).deny
    assert dispatch.execute(retry)["key"] == second["key"]
    assert len(launches) == 2


def test_plain_native_roles_need_no_worker_registration(project):
    root, _ = project
    for runtime, tool, key in (("claude", "Agent", "subagent_type"), ("codex", "spawn_agent", "agent_type"),
                               ("grok", "spawn_subagent", "subagent_type")):
        payload = {"cwd": str(root), "han_runtime": runtime, "session_id": "owner", "tool_name": tool,
                   "tool_input": {key: "chef:researcher", "prompt": "Read fruit.txt"}}
        assert not subagents.decide(payload).deny
    assert Store().list() == []
    assert not (user_config.path().parent / "dispatch").exists()


def test_new_owner_collects_existing_work_without_copying_ids(project):
    root, launches = project
    argv = ["R1", "--role", "researcher"]
    assert not mission.decide(host(root, argv)).deny
    first = dispatch.execute(argv)
    (root / "state/ACTIVE").write_text('{"id":"sample","session":"new-owner","runtime":"claude"}')
    payload = {**host(root, argv, "claude"), "session_id": "new-owner"}
    (root / "state/ACTIVE").write_text('{"id":"sample","session":"new-owner","runtime":"claude"}')
    assert not mission.decide(payload).deny
    collected = dispatch.execute(argv)
    assert collected["key"] == first["key"] and len(launches) == 1
    assert collected["request"]["ownerSession"] == "new-owner"


def test_partial_work_requires_explicit_inspection_and_retry(project, monkeypatch):
    root, _ = project
    monkeypatch.setattr(controller, "launch_supervisor", lambda store, job, directory: store.finish(
        job["key"], job["token"], {"ok": False, "error": "interrupted read"}, status="needs-inspection"))
    base = ["R1", "--role", "researcher"]
    assert not mission.decide(host(root, base)).deny
    first = dispatch.execute(base)
    retry = [*base, "--retry"]
    assert "inspection" in mission.decide(host(root, retry)).deny
    reconcile = [*base, "--reconcile"]
    assert not mission.decide(host(root, reconcile)).deny
    assert dispatch.execute(reconcile)["status"] == "failed"
    assert len(list((root / "state/sample/details").glob("dispatch-inspection-*.json"))) == 1
    assert not mission.decide(host(root, retry, tool_use_id="retry-2")).deny
    assert dispatch.execute(retry)["key"] != first["key"]


def test_literal_invocation_and_bounded_vcs_reads(project):
    root, _ = project
    command = host(root, ["R1", "--role", "researcher"])["tool_input"]["command"]
    assert dispatch.invocation(f'rg "{command}" README.md', "Bash") is None
    for changed in (command + "; echo extra", command.replace("chef_cli.py", "other/chef_cli.py")):
        with pytest.raises(ValueError):
            dispatch.invocation(changed, "Bash")
    for query in ('p4 -c orchard files //depot/fruit#head', 'p4 print //depot/fruit#head',
                  'Get-Content fruit.txt', 'rg apples fruit.txt'):
        assert readonly(query)
    for denied in ('python -c "print(1)"', 'p4 print -ofruit.txt //depot/fruit',
                   'p4 -L log.txt info', 'p4 sync //depot/...', 'p4 submit -c 12'):
        assert not readonly(denied)
