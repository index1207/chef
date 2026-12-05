import hashlib

import json

import os

import sys

import subprocess

import tomllib

from pathlib import Path

from types import SimpleNamespace

import pytest

from chef.workers import backends, read_operations as queries

from tests.integration.workers.read_setup import digest, worker, provider_settings


def test_codex_core_environment_delivers_only_the_bound_context_to_query_children(worker, tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    owner = {"runtime": "claude", "session": "fictional-owner", "mission": "fictional-mission",
             "state": str(state), "files": []}
    (state / "ACTIVE").write_text(json.dumps({"id": owner["mission"], "session": owner["session"],
                                             "runtime": owner["runtime"]}), encoding="utf-8")
    outside = tmp_path / "unregistered.txt"
    outside.write_text("unregistered", encoding="utf-8")
    directory = tmp_path / "job space '한글' 🚀"
    monkeypatch.setattr(backends, "auth", lambda *_: "/fictional/codex")
    monkeypatch.setenv("FICTIONAL_PARENT_ONLY", "must-not-inherit")
    settings = {"codexArguments": ["-c", 'shell_environment_policy.set.PRESERVED_VALUE="kept"',
                                   "-c", 'shell_environment_policy.set.CHEF_WORKER_CONTEXT="stale"']}
    phases = []

    def fake_codex(argv, prompt, **kwargs):
        # Emulate Codex's core inheritance and dotted CLI overrides, then run
        # genuine query subprocesses with the resulting shell environment.
        policy = {"inherit": "core", "set": {"EXISTING_VALUE": "unchanged"}}
        for index, option in enumerate(argv[:-1]):
            if option != "-c":
                continue
            overlay = tomllib.loads(argv[index + 1]).get("shell_environment_policy")
            if overlay is not None:
                assert set(overlay) == {"set"}
                policy["set"].update(overlay["set"])
        assert policy["inherit"] == "core"
        assert policy["set"]["PRESERVED_VALUE"] == "kept"
        assert policy["set"]["EXISTING_VALUE"] == "unchanged"
        assert policy["set"][backends.context.ENV] == kwargs["env"][backends.context.ENV] == str(directory / "context.json")
        data = json.loads(Path(policy["set"][backends.context.ENV]).read_text(encoding="utf-8"))
        monkeypatch.setattr(backends.context, "read", lambda: data)
        backends.context.normalize({"hook_event_name": "SessionStart", "session_id": "test-thread", "cwd": worker["cwd"]},
                                   "codex")
        phases.append(data["phase"])
        if data["phase"] == "work":
            core_keys = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "LOCALAPPDATA"}
            shell_env = {key: value for key, value in kwargs["env"].items() if key.upper() in core_keys}
            assert backends.context.ENV not in shell_env and "FICTIONAL_PARENT_ONLY" not in shell_env
            shell_env.update(policy["set"])
            entry = data["readOperations"]["entrypoint"]

            def query(*arguments):
                child = subprocess.run([entry["python"], entry["path"], "query", *arguments],
                    cwd=worker["cwd"], env=shell_env, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, encoding="utf-8", timeout=20)
                return child.returncode, json.loads(child.stdout)

            code, result = query("read", "--path", "chapter.txt")
            assert code == 0 and result["ok"] and result["lines"] == ["첫째 줄", "둘째 줄", "마지막 줄"]
            code, result = query("exists", "--path", "optional.txt")
            assert code == 0 and result["ok"] and result["exists"] is False
            code, result = query("read", "--path", str(outside))
            assert code == 1 and not result["ok"] and "outside" in result["error"]
        output = "\n".join(json.dumps(event) for event in (
            {"type": "item.completed", "item": {"type": "agent_message", "text": "READY"}},
            {"type": "turn.completed"}))
        return SimpleNamespace(returncode=0, stdout=output, stderr="")

    monkeypatch.setattr(backends.process, "run", fake_codex)
    result = backends.run("codex", "researcher", "Read the fictional chapter.", cwd=worker["cwd"],
                          owner=owner, settings=settings, context_dir=directory, timeout=10)
    assert result["ok"] and phases == ["work"]







def test_external_verifier_receives_the_bound_argv_and_frozen_read_scope(worker, tmp_path, monkeypatch):
    from chef.workers import verification

    state = tmp_path / "state"
    state.mkdir()
    owner = {"runtime": "claude", "session": "fictional-owner", "mission": "fictional-mission",
             "state": str(state), "files": []}
    plan = state / owner["mission"] / "verification.json"
    plan.parent.mkdir()
    plan.write_text(json.dumps({"commands": [{"argv": ["echo", "checked"]}]}), encoding="utf-8")
    owner["verification"] = verification.bind({"role": "verifier", "verificationPlan": str(plan),
        "project": worker["cwd"], "unit": "V1"}, owner)
    (state / "ACTIVE").write_text(json.dumps({"id": owner["mission"], "session": owner["session"], "runtime": "claude"}))
    reference = tmp_path / "reference.txt"
    reference.write_text("reference")
    settings = {"readOnlySources": {str(reference): digest(reference)}}
    monkeypatch.setattr(backends, "auth", lambda *_: "/fictional/claude")
    prompts = []

    def run(argv, prompt, **kwargs):
        data = json.loads(Path(kwargs["env"][backends.context.ENV]).read_text())
        assert data["pid"] == os.getpid()
        assert data["readOperations"]["sources"] == {str(reference.resolve()): digest(reference)}
        monkeypatch.setattr(backends.context, "read", lambda: data)
        backends.context.normalize({"hook_event_name": "SessionStart", "session_id": data["expectedSession"],
                                    "cwd": worker["cwd"]}, "claude")
        if data["phase"] == "work":
            actual, _ = json.JSONDecoder().raw_decode(prompt.split("exactly this argv: ", 1)[1])
            expected = [data["readOperations"]["entrypoint"]["python"], str(verification.UNIFIED), "verify", "V1",
                        "--plan", str(plan), "--runtime", owner["runtime"], "--project", worker["cwd"],
                        "--mission", owner["mission"]]
            assert actual == expected
            assert not verification.invocation_denial(actual[1], actual[2:], data)
        prompts.append(prompt)
        return SimpleNamespace(returncode=0, stdout=json.dumps({"type": "result", "subtype": "success", "result": "done"}), stderr="")

    monkeypatch.setattr(backends.process, "run", run)
    result = backends.run("claude", "verifier", "Verify assigned inputs.", cwd=worker["cwd"], owner=owner,
                          settings=settings, context_dir=tmp_path / "attempt", timeout=10)
    assert result["ok"]
    assert len(prompts) == 1 and "do not add shell" in prompts[0]
    assert (tmp_path / "attempt/prompt.txt").read_text(encoding="utf-8") == prompts[0]

from tests.support import scenario
from tests.integration.workers.read_setup import make_worker


def test_native_read_scope_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_native_read_uses_the_actual_subdirectory', [{}]),
        ('test_literal_legacy_reads_remain_available', [{'command': command} for command in ['Get-Content -LiteralPath chapter.txt -Encoding utf8', 'cat chapter.txt', 'head -n 2 chapter.txt', 'rg -n text chapter.txt', 'rg --files', 'git status --short', 'git diff --no-ext-diff --no-textconv -- chapter.txt']]),
        ('test_legacy_read_syntax_cannot_hide_external_paths', [{'command': command} for command in ['Get-Content ../outside.txt', 'cat ../outside.txt', 'rg pattern ../outside.txt', 'grep -f ../outside.txt chapter.txt', 'Get-Content chapter.txt,../../outside.txt', 'Get-Content ~/outside.txt', 'Get-Content @paths', 'Get-Content FileSystem::C:/outside.txt', 'git diff', 'git diff --no-ext-diff --no-textconv -- ../outside.txt']]),
        ('test_only_the_registered_interpreter_can_invoke_a_query', [{}]),
        ('test_query_cli_has_no_unbound_standalone_execution', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('native_read_scope_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    worker = make_worker(tmp_path)
                    if case_id == 'test_native_read_uses_the_actual_subdirectory':
                        child = Path(worker["cwd"], "child")
                        child.mkdir()
                        payload = {"han_worker": worker, "cwd": str(child), "tool_name": "Read",
                                   "tool_input": {"file_path": "../chapter.txt"}}
                        assert queries.native_read_denial(payload) == ""
                        payload["tool_input"]["file_path"] = "../../outside"
                        assert queries.native_read_denial(payload)
                    if case_id == 'test_literal_legacy_reads_remain_available':
                        command = values['command']
                        payload = {"han_worker": worker, "tool_name": "PowerShell", "tool_input": {"command": command}}
                        assert queries.readonly_shell_denial(payload) == ""
                    if case_id == 'test_legacy_read_syntax_cannot_hide_external_paths':
                        command = values['command']
                        payload = {"han_worker": worker, "tool_name": "PowerShell", "tool_input": {"command": command}}
                        assert queries.readonly_shell_denial(payload)
                    if case_id == 'test_only_the_registered_interpreter_can_invoke_a_query':
                        command = f'"{Path(worker["cwd"], "python.exe")}" "{queries.SCRIPT}" query read --path chapter.txt'
                        assert queries.invocation_denial({"han_worker": worker, "tool_name": "PowerShell", "tool_input": {"command": command}})
                    if case_id == 'test_query_cli_has_no_unbound_standalone_execution':
                        from chef.workers import context

                        monkeypatch.setattr(context, "read", lambda: None)
                        assert queries.main(["exists", "--path", "sample"]) == 1
                        assert "live Chef worker context" in json.loads(capsys.readouterr().out)["error"]


def test_native_read_scope_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_cli_discards_a_read_result_after_context_changes', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('native_read_scope_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    worker = make_worker(tmp_path)
                    if case_id == 'test_cli_discards_a_read_result_after_context_changes':
                        from chef.workers import context

                        values = iter((worker, {**worker, "revoked": True}))
                        monkeypatch.setattr(context, "read", lambda: next(values))
                        assert queries.main(["read", "--path", "chapter.txt"]) == 1
                        output = json.loads(capsys.readouterr().out)
                        assert "context changed" in output["error"] and "lines" not in output
