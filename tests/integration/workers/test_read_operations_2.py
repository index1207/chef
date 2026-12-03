import hashlib

import json

import os

import sys

from pathlib import Path

from types import SimpleNamespace

import pytest

from chef.workers import backends, read_operations as queries

from tests.integration.workers.read_setup import digest, worker, provider_settings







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
        Path(data["ready"]).write_text(data["digest"])
        Path(data["guardReady"]).write_text(data["digest"])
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
    assert "do not add shell" in prompts[1]
    assert (tmp_path / "attempt/prompt.txt").read_text(encoding="utf-8") == prompts[1]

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
