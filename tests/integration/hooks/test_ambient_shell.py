"""The mission hook is not an ambient shell authority."""

import json
import os
import subprocess
import sys

import pytest

from chef.guards import mission
from chef.locations import PLUGIN_ROOT
from tests.support import isolate


@pytest.fixture
def project(tmp_path, monkeypatch):
    isolate(monkeypatch, tmp_path)
    for name in ("CHEF_WORKER_CONTEXT", "CHEF_HERMES_WORKER", "GROK_HOOK_EVENT", "GROK_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "project"
    config = root / ".claude/orchestrator"
    config.mkdir(parents=True)
    (config / "adapter.json").write_text(json.dumps({
        "schema": 1, "paths": {"stateDir": "state"},
        "guard": {
            "deny": [{"pattern": "fixture-shell", "reason": "legacy classifier"}],
            "p4Deny": [{"commands": ["shelve"], "reason": "legacy P4 classifier"}],
            "p4Client": {"require": True},
            "allowOnceParticipants": ["chef-mission", "fixture-extension"],
        },
    }), encoding="utf-8")
    folder = root / "state/fixture"
    folder.mkdir(parents=True)
    (folder / "allow-once").write_bytes(b"p4 shelve -f -c 100\n")
    return root


def shell_payload(project, runtime, command, **kwargs):
    return {
        "cwd": str(project), "session_id": "owner", "han_runtime": runtime,
        "tool_name": "PowerShell" if runtime == "codex" else "Bash",
        "tool_input": {"command": command, **kwargs},
    }


@pytest.mark.parametrize("runtime", ["claude", "codex", "grok"])
def test_ambient_shell_skips_command_rules_and_exception_broker(project, runtime, monkeypatch):
    state = project / "state"
    active = state / "ACTIVE"
    content = json.dumps({"id": "fixture", "session": "owner", "runtime": runtime}).encode()
    active.write_bytes(content)
    os.utime(active, (1000, 1000))

    def not_ambient_authority(*_, **__):
        pytest.fail("ordinary shell must not call a Chef permission classifier or broker")

    for name in ("judge_command", "execution_write_reason", "consume_shared_allow_once"):
        monkeypatch.setattr(mission, name, not_ambient_authority)
    monkeypatch.setattr(mission.question_write_guard, "question_write_reason", not_ambient_authority)

    for command in (
        "fixture-shell --new-flag | fixture-next; fixture-new",
        "p4 shelve -f -c 100",
        "p4 --new-global-option shelves --new-command-option",
        "rg 'chef_cli.py|mission_control.py|worker.py' notes",
        f'"{sys.executable}" "{project / "chef_cli.py"} dispatch u1 --role dev-small',
        f'"{sys.executable}" "{project / "worker.py"} run u1 --session foreign --runtime codex',
    ):
        payload = shell_payload(project, runtime, command)
        payload["toolInputTruncated"] = runtime == "grok"
        assert mission.render_output(mission.decide(payload)) == {}, command

    assert active.read_bytes() == content
    assert active.stat().st_mtime > 1000, "Skipping permission analysis must preserve owner activity"
    assert (state / "fixture/allow-once").read_bytes() == b"p4 shelve -f -c 100\n"
    assert not (state / "fixture/allow-once.receipts").exists()


@pytest.mark.parametrize("runtime", ["claude", "codex", "grok"])
def test_native_hook_outputs_no_permission_decision(project, runtime):
    (project / "state/ACTIVE").write_text(json.dumps({
        "id": "fixture", "session": "owner", "runtime": runtime,
    }), encoding="utf-8")
    payload = shell_payload(project, runtime, "p4 shelve -f -c 100")
    payload["hook_event_name"] = "PreToolUse"
    if runtime == "grok":
        payload.update(hookEventName="pre_tool_use", toolName="run_terminal_command", toolInput=payload.pop("tool_input"))
        payload.pop("tool_name")
        payload["toolInputTruncated"] = True
    folder = "codex" if runtime == "codex" else "hooks"
    result = subprocess.run(
        [sys.executable, str(PLUGIN_ROOT / folder / "mission_guard.py")],
        input=json.dumps(payload),
        text=True, encoding="utf-8", capture_output=True, cwd=project, check=True,
    )
    assert result.stdout == "", result.stdout


def test_unrecognized_native_shell_input_is_left_to_the_host(project):
    payload = shell_payload(project, "codex", "one-command", cmd="other-command", workdir=5)
    assert mission.render_output(mission.decide(payload)) == {}


def test_verification_evidence_is_reserved_for_bundled_commands(project):
    evidence = project / "state/fixture/verification"
    evidence.mkdir()
    log = evidence / "check.log"
    for runtime in ("claude", "codex", "grok", "hermes"):
        shell = shell_payload(project, runtime, f'echo sample > "{log}"')
        edit = {**shell, "tool_name": "Write", "tool_input": {"file_path": str(log)}}
        for payload in (shell, edit):
            assert "verification files" in mission.decide(payload).deny, runtime
        assert not mission.decide(shell_payload(project, runtime, f'cat "{log}"')).deny, runtime
        assert not mission.decide(shell_payload(project, runtime, 'echo sample > "notes.txt"')).deny, runtime
    assert not log.exists()


def test_ambiguous_shell_event_cannot_authorize_a_mission_transition(project, monkeypatch):
    from chef.mission import transitions

    monkeypatch.chdir(project)
    active = project / "state/ACTIVE"
    old = {"id": "fixture", "session": "owner", "runtime": "codex"}
    active.write_text(json.dumps(old), encoding="utf-8")
    argv = ["close", "fixture", "--runtime", "codex", "--session", "owner", "--project", str(project),
            "--request", "ambiguous-fixture"]
    command = " ".join([f'\"{sys.executable}\"', "-B", f'\"{transitions.SCRIPT}\"',
                        *[f'\"{value}\"' for value in argv]])
    payload = shell_payload(project, "codex", command, cmd="echo different-command")

    assert mission.render_output(mission.decide(payload)) == {}
    with pytest.raises(FileNotFoundError):
        transitions.execute(transitions.arguments(argv))
    assert json.loads(active.read_bytes()) == old
