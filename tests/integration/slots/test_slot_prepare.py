"""Prepare failures and Perforce client mismatches refuse the slot."""
import json
import os
from chef.infrastructure import locking
import sys

import pytest
from chef.slots import commands as slots

from tests.support import isolate

TICK = """\
import os, sys
ticks, label, pause = sys.argv[1], sys.argv[2], float(sys.argv[3])
os.makedirs(ticks, exist_ok=True)
fail_name = sys.argv[4] if len(sys.argv) > 4 else ""
exit_code = int(sys.argv[5]) if len(sys.argv) > 5 else 1
with open(os.path.join(ticks, label), "a") as handle:
    handle.write(label + " start\\n")
sys.exit(exit_code if fail_name and fail_name in label else 0)
"""

FAKE_P4 = r"""
import json, os, sys
path = os.environ["FAKE_P4_STATE"]
state = json.load(open(path)) if os.path.exists(path) else {}
state.setdefault("clients", ["Main"])
state.setdefault("specs", {})
state.setdefault("calls", [])
args = sys.argv[1:]
if args[0] == "info":
    print("User name: u")
    print("Client name: " + state.get("info_client", "fake_host"))
    json.dump(state, open(path, "w"))
    sys.exit(0)
assert args[0] == "-c", args
client, rest = args[1], args[2:]
state["calls"].append(args[:2] + rest)
spec = "Client:\t{c}\n\nOwner:\tu\n\nRoot:\t/old\n\nDescription:\n\tCreated by u.\n\nView:\n\t//Depot/Main/... //{c}/...\n"
if rest[:2] == ["clients", "-e"]:
    if rest[2] in state["clients"]:
        print("Client " + rest[2] + " 2026/10/15 root /x 'd'")
elif rest[:2] == ["client", "-o"] and rest[2] == "-S":
    sys.stdout.write(spec.format(c=rest[4]))
elif rest[:2] == ["client", "-o"] and rest[2] in state["specs"]:
    sys.stdout.write(state["specs"][rest[2]])
elif rest[:2] == ["client", "-o"]:
    sys.stdout.write(spec.format(c=rest[2]))
elif rest == ["client", "-i"]:
    state["specs"][client] = sys.stdin.read()
    state["clients"].append(client)
elif rest[:2] == ["client", "-d"]:
    state["clients"].remove(rest[2])
    state["specs"].pop(rest[2], None)
elif rest[:2] == ["changes", "-m1"]:
    print("Change 12345 on 2026/10/15 by u@Main 'd'")
elif rest[0] == "sync":
    pass
else:
    sys.exit("unsupported: " + " ".join(rest))
json.dump(state, open(path, "w"))
"""


@pytest.fixture
def project(tmp_path, capsys, monkeypatch):
    isolate(monkeypatch, tmp_path)
    root = tmp_path / "proj"
    root.mkdir()
    helper = tmp_path / "tick.py"
    helper.write_text(TICK, encoding="utf-8")
    fake = tmp_path / "fake_p4.py"
    fake.write_text(FAKE_P4, encoding="utf-8")
    state = tmp_path / "p4.json"
    monkeypatch.setenv("FAKE_P4_STATE", str(state))
    monkeypatch.setattr(slots, "ensure_launcher", lambda config: None)
    slot_root = tmp_path / "slot_root"
    ticks = tmp_path / "ticks"

    def write_adapter(prepare, **extra):
        folder = root / ".claude/orchestrator"
        folder.mkdir(parents=True, exist_ok=True)
        adapter = {"schema": 1, "project": "FAKE", "paths": {"vcsRoot": ".", "stateDir": "_My/missions"},
                   "slots": {"enabled": True, "terminal": "wt", "names": ["a", "x"], "client": "fake_{name}",
                             "prepare": prepare, "refresh": [step["id"] for step in prepare[:1] if isinstance(step, dict) and "id" in step],
                             "editor": '"{py}" -c "print(1)"', **extra}}
        (folder / "adapter.json").write_text(json.dumps(adapter), encoding="utf-8")
        (folder / "local.json").write_text(json.dumps({"slots": {"root": str(slot_root).replace("\\", "/")},
                                                       "vars": {"py": sys.executable.replace("\\", "/"),
                                                                "helper": str(helper).replace("\\", "/"),
                                                                "ticks": str(ticks).replace("\\", "/")}}), encoding="utf-8")

    def run(*args):
        capsys.readouterr()
        code = slots.main(["--project", str(root), *args])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    def step(step_id, group, fail=""):
        args = f"{fail} 1" if fail else ""
        return {"id": step_id, "group": group,
                "run": f'"{{py}}" "{{helper}}" "{{ticks}}" {{name}}-{step_id} 0 {args}'}

    return {"root": root, "slot_root": slot_root, "fake": fake, "state": state, "write": write_adapter, "run": run, "step": step}


def test_prepare_failure_needs_resume_not_refresh(project):
    project["write"]([project["step"]("one", 1, fail="one")])
    assert project["run"]("create", "x")[0] != slots.OK
    rows = slots.Rows(str(project["root"] / "_My/missions/slots.tsv"))
    assert rows.find("x")["state"].startswith("failed")
    code, out, _ = project["run"]("refresh", "x")
    assert code == slots.FAILED and "resume" in out
    assert project["run"]("remove", "x", "--yes")[0] == slots.OK


def test_not_ready_slot_cannot_run(project):
    project["write"]([project["step"]("one", 1)])
    slot = project["slot_root"] / "a"
    (slot / "_My/missions").mkdir(parents=True)
    slots.Rows(str(project["root"] / "_My/missions/slots.tsv")).upsert(
        "a", path=str(slot), client="fake_a", created="2026-10-01", synced="2026-10-02", state="creating")
    code, out, _ = project["run"]("run", "a", "go")
    assert code == slots.FAILED and "거부" in out


def _use_p4(project):
    (project["root"] / ".p4config").write_text("P4PORT=x:1666\nP4CLIENT=fake_Main\nP4USER=u\n", encoding="utf-8")
    path = project["root"] / ".claude/orchestrator/adapter.json"
    adapter = json.loads(path.read_text(encoding="utf-8"))
    adapter["slots"].update({"vcs": "perforce", "stream": "//Depot/Main", "mainClient": "fake_Main",
                              "p4": [sys.executable, str(project["fake"])]})
    path.write_text(json.dumps(adapter), encoding="utf-8")


def test_client_is_main_and_foreign_root_are_refused(project):
    project["write"]([project["step"]("one", 1)], client="fake_Main")
    _use_p4(project)
    project["state"].write_text(json.dumps({"clients": ["fake_Main"], "specs": {}, "calls": []}), encoding="utf-8")
    slot = project["slot_root"] / "a"
    slot.mkdir(parents=True)
    slots.Rows(str(project["root"] / "_My/missions/slots.tsv")).upsert(
        "a", path=str(slot), client="fake_Main", created="2026-10-01", synced="2026-10-02", state="ready")
    for args in (["refresh", "a"], ["remove", "a", "--yes"]):
        code, out, _ = project["run"](*args)
        assert code == slots.FAILED and "메인" in out
    project["write"]([project["step"]("one", 1)])
    _use_p4(project)
    created, out, err = project["run"]("create", "x")
    assert created == slots.OK, (out, err)
    state = json.loads(project["state"].read_text(encoding="utf-8"))
    state["specs"]["fake_x"] = slots.set_field(state["specs"]["fake_x"], "Root", "/elsewhere")
    project["state"].write_text(json.dumps(state), encoding="utf-8")
    code, out, _ = project["run"]("remove", "x", "--yes")
    assert code == slots.FAILED and "Root" in out
    assert (project["slot_root"] / "x").is_dir()


def test_before_run_extension_owns_the_dispatch_admission_lease(project, monkeypatch):
    from chef.workers import admission

    original = slots.Runner.run_steps
    seen = []

    def run_steps(runner, name, steps):
        if runner.namespace == "beforeRun":
            path = admission.project_path(runner.config.slot_path(name))
            seen.append(locking.FileLock(path, "observe admission").read_pid())
            assert seen[-1] == os.getpid()
        return original(runner, name, steps)

    monkeypatch.setattr(slots.Runner, "run_steps", run_steps)
    project["write"]([project["step"]("one", 0)], beforeRun=[project["step"]("extension", 0)])
    assert project["run"]("create", "x")[0] == slots.OK
    assert seen == [os.getpid()]
