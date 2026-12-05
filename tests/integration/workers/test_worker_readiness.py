"""Managed startup uses provider sessions, never model text or a shell probe."""

import io
import json
import os
from types import SimpleNamespace

import pytest

from chef.guards import mission
from chef.locations import PLUGIN_ROOT
from chef.workers import backends, context


@pytest.mark.parametrize("runtime", backends.RUNTIMES)
def test_worker_denial_uses_only_the_supported_permission_shape(runtime, monkeypatch, capsys):
    monkeypatch.setenv(context.ENV, "fixture")
    monkeypatch.setattr(mission.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b"{}")))
    monkeypatch.setattr(mission, "normalize_payload", lambda payload, runtime: payload)
    monkeypatch.setattr(mission, "log_payload", lambda payload: None)
    monkeypatch.setattr(mission, "decide", lambda payload: mission.Outcome(deny="Scoped edit denied"))
    assert mission.main(runtime) == 0
    assert json.loads(capsys.readouterr().out) == {"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "Scoped edit denied"}}


def test_grok_exposes_ordinary_shell_without_overriding_native_permissions(tmp_path):
    config = {"instructions": "Read the orchard handbook.", "model": "inherit", "effort": "inherit", "session": "sample"}
    tail = (config, str(tmp_path), tmp_path, {})
    argv = backends.command("grok", "grok", "dev-small", *tail)
    assert "Bash" in argv[argv.index("--tools") + 1].split(",")
    assert "Bash" not in argv[argv.index("--disallowed-tools") + 1].split(",")
    assert not any(value == "--allow" and argv[index + 1] == "Bash" for index, value in enumerate(argv))
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert "--json-schema" in argv, "Grok still returns scoped edit proposals"
    for role, owner in (("researcher", {}), ("verifier", {"supervisedVerification": True})):
        read = backends.command("grok", "grok", role, *tail, worker_data={"owner": owner})
        assert "Bash" not in read[read.index("--tools") + 1].split(",")


def test_claude_projects_native_permissions_without_their_unrelated_hooks(tmp_path, monkeypatch):
    source = tmp_path / "selected.json"
    source.write_text(json.dumps({
        "permissions": {"deny": ["Bash(secret *)"], "ask": ["Bash(prompt *)"],
                        "allow": ["Bash(test *)"]},
        "hooks": {"PreToolUse": [{"hooks": [{"command": "unrelated-native-hook"}]}]},
    }), encoding="utf-8")
    monkeypatch.setattr(backends.claude, "selected_settings", lambda *_: [source])
    config = {"instructions": "Test", "model": "inherit", "effort": "inherit", "session": "sample"}
    argv = backends.command("claude", "native", "dev-small", config, str(tmp_path), tmp_path, {})
    assert "Bash" in argv[argv.index("--tools") + 1].split(",")
    assert "Bash" not in argv[argv.index("--allowedTools") + 1].split(",")
    effective = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    permissions = effective["permissions"]
    assert permissions["allow"][-1] == "Bash(test *)" and "Bash" not in permissions["allow"]
    assert "Bash(secret *)" in permissions["deny"] and permissions["ask"] == ["Bash(prompt *)"]
    assert "unrelated-native-hook" not in json.dumps(effective)
    assert set(effective["hooks"]) == {"SessionStart", "PreToolUse"}


@pytest.mark.parametrize("pre_tool_trust", ("trusted", "untrusted", "modified", None))
def test_codex_native_writer_hook_trust_is_separate_from_startup(pre_tool_trust):
    from chef.workers import codex_hooks

    path = PLUGIN_ROOT / "codex/hooks.json"
    manifest = json.loads(path.read_bytes())["hooks"]
    selectors = {"SessionStart": "session_rules.py", "PreToolUse": "mission_guard.py"}
    rows = []
    for name, script in selectors.items():
        for group in manifest[name]:
            for handler in group["hooks"]:
                command = handler.get("commandWindows" if os.name == "nt" else "command") or handler["command"]
                if script not in command or (pre_tool_trust is None and name == "PreToolUse"):
                    continue
                rows.append({"eventName": name[0].lower() + name[1:], "handlerType": "command",
                             "source": "plugin", "enabled": True, "matcher": group["matcher"],
                             "sourcePath": str(path), "command": command.replace("${PLUGIN_ROOT}", str(PLUGIN_ROOT)),
                             "currentHash": "native", "trustStatus": pre_tool_trust if name == "PreToolUse" else "trusted"})
    if pre_tool_trust == "trusted":
        codex_hooks.require_writer_hooks(rows)
    else:
        with pytest.raises(ValueError, match="trusted Chef PreToolUse"):
            codex_hooks.require_writer_hooks(rows)


def test_codex_writer_attests_typed_hooks_before_checkout_or_native_turn(tmp_path, monkeypatch):
    from chef.workers import codex_hooks, identity

    state = tmp_path / "state"
    state.mkdir()
    (state / "ACTIVE").write_text('{"id":"fixture","session":"owner","runtime":"claude"}', encoding="utf-8")
    owner = {"runtime": "claude", "session": "owner", "mission": "fixture", "state": str(state), "lease": {"fixture": True}}
    monkeypatch.setattr(backends, "auth", lambda *_: "native")
    monkeypatch.setattr(backends, "role_config", lambda *_: {
        "instructions": "Read the orchard handbook.", "model": "inherit", "effort": "inherit"})
    monkeypatch.setattr(identity, "bind_context", lambda data: None)
    monkeypatch.setattr(codex_hooks, "inventory", lambda *a: [])
    monkeypatch.setattr(context, "project_lifecycle", lambda *a: pytest.fail("no checkout before verifying typed hooks"))
    monkeypatch.setattr(backends.process, "run", lambda *a, **k: pytest.fail("no typed writer launch when hooks are missing"))
    with pytest.raises(ValueError, match="trusted Chef PreToolUse"):
        backends.run("codex", "dev-small", "Check fruit totals.", cwd=str(tmp_path), owner=owner,
                     context_dir=tmp_path / "attempt", timeout=10)


@pytest.mark.parametrize("runtime", backends.RUNTIMES)
@pytest.mark.parametrize("event", ("none", "actual", "mismatch"))
def test_only_real_session_start_accepts_the_model_result(runtime, event, tmp_path, monkeypatch):
    workspace = tmp_path / "project"
    state = workspace / "state"
    state.mkdir(parents=True)
    owner = {"runtime": "claude", "session": "owner", "mission": "fixture", "state": str(state)}
    (state / "ACTIVE").write_text(json.dumps({"id": "fixture", "session": "owner", "runtime": "claude"}),
                                  encoding="utf-8")
    monkeypatch.setattr(backends, "auth", lambda *_: "native")
    monkeypatch.setattr(backends, "role_config", lambda *_: {
        "instructions": "Read the orchard handbook.", "model": "inherit", "effort": "inherit"})
    monkeypatch.setattr(backends.observations, "collect", lambda *a, **k: {})
    calls = []

    def actual_tool_event(argv, prompt, *, env, **kwargs):
        from pathlib import Path

        calls.append(argv)
        contents = Path(env[context.ENV]).read_text(encoding="utf-8")
        data = json.loads(contents)
        session = data.get("expectedSession") or "observed-codex"
        if event != "none":
            with monkeypatch.context() as hook:
                hook.setenv(context.ENV, env[context.ENV])
                context.normalize({"hook_event_name": "SessionStart", "session_id": session,
                                   "cwd": str(workspace)}, runtime)
        if event == "mismatch":
            session = "other-native-session"
        if runtime == "codex":
            rows = [{"type": "thread.started", "thread_id": session},
                    {"type": "item.completed", "item": {"type": "agent_message", "text": "I am ready"}},
                    {"type": "turn.completed"}]
        else:
            rows = [{"type": "result", "subtype": "success", "result": "I am ready", "session_id": session}]
        return SimpleNamespace(returncode=0, stderr="", stdout="\n".join(json.dumps(row) for row in rows))

    monkeypatch.setattr(backends.process, "run", actual_tool_event)
    args = (runtime, "researcher", "Check fruit totals.")
    kwargs = {"cwd": str(workspace), "owner": owner, "context_dir": tmp_path / "attempt", "timeout": 10}
    if event == "actual":
        assert backends.run(*args, **kwargs)["ok"]
    else:
        error = "did not acknowledge SessionStart" if event == "none" else "output differs"
        with pytest.raises(ValueError, match=error):
            backends.run(*args, **kwargs)
    assert len(calls) == 1
    assert "Read the orchard handbook." in " ".join(calls[0])


def test_ordinary_shell_does_not_run_project_policy_or_treat_a_name_collision_as_chef(tmp_path, monkeypatch):
    data = {"phase": "work", "role": "dev-small", "backend": "codex", "cwd": str(tmp_path),
            "owner": {"session": "owner", "runtime": "codex", "state": str(tmp_path / "state")}}
    payload = {"cwd": str(tmp_path), "han_worker": data, "tool_name": "PowerShell", "tool_input": {}}
    monkeypatch.setattr(context, "project_denial", lambda *a, **k: pytest.fail("not a structured project operation"))
    for command in (
        "custom-builder --future-option | Select-String result",
        "python worker.py run --flag",
        "p4 shelve -f -c 123",
    ):
        assert context.denial({**payload, "tool_input": {"command": command, "workdir": ".."}}) == ""
    assert context.denial({**payload, "tool_input": {"command": f'python "{PLUGIN_ROOT / "chef_cli.py"}" complete V1'}})


def test_ordinary_shell_workdir_is_a_host_decision_but_structured_write_is_scoped(tmp_path, monkeypatch):
    data = {"phase": "work", "role": "dev-small", "backend": "codex", "cwd": str(tmp_path),
            "owner": {"session": "owner", "runtime": "codex", "state": str(tmp_path / "state"),
                      "files": ["assigned.txt"]}}
    monkeypatch.setattr(context, "read", lambda: data)
    payload = {"cwd": str(tmp_path), "session_id": "native", "tool_name": "PowerShell",
               "tool_input": {"command": "build.cmd", "workdir": ".."}}
    assert context.denial(context.normalize(payload, "codex")) == ""
    calls = []
    monkeypatch.setattr(context, "project_denial", lambda p, d: calls.append(p) or "")
    edit = {**payload, "tool_name": "Write", "tool_input": {"file_path": "other.txt"}}
    assert "outside the assigned files" in context.denial(context.normalize(edit, "codex"))
    assert not calls
    edit["tool_input"]["file_path"] = "assigned.txt"
    assert context.denial(context.normalize(edit, "codex")) == "" and len(calls) == 1
