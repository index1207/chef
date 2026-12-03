import hashlib

import io

import json

import os

import subprocess

import sys

from types import SimpleNamespace

import pytest

from chef.guards import mission

from chef.locations import PLUGIN_ROOT

from chef.mission.state import readonly_arguments

from chef.runtimes import hooks

from chef.workers import context, read_operations, verification

from tests.integration.workers.control_setup import WORKER_READ_COMMANDS, owner_arguments, wrong_selector, read_arguments, worker, command, payload







@pytest.mark.parametrize("link_kind", ["hard", "symbolic"])
def test_worker_control_script_aliases_cannot_reuse_frozen_authority(worker, monkeypatch, tmp_path, link_kind):
    official = tmp_path / "official/chef_cli.py"
    official.parent.mkdir()
    official.write_text("# fixed fictional CLI", encoding="utf-8")
    alias = tmp_path / "alias/chef_cli.py"
    alias.parent.mkdir()
    try:
        if link_kind == "hard":
            os.link(official, alias)
        else:
            alias.symlink_to(official)
    except OSError as error:
        pytest.skip("host cannot create this link: " + str(error))
    monkeypatch.setattr(verification, "UNIFIED", official)
    monkeypatch.setattr(read_operations, "SCRIPT", official)
    worker["readOperations"] = read_operations.bind({}, worker["cwd"])
    arguments = ["mission", "context", "--runtime", "codex", "--mission", "garden", "--project", worker["cwd"]]
    assert verification.control_read(str(official), arguments, worker)
    assert not verification.control_read(str(alias), arguments, worker)
    argv = verification.invocation(worker)
    assert verification.permitted(str(official), argv[2:], worker)
    assert not verification.permitted(str(alias), argv[2:], worker)

from tests.support import scenario
from tests.integration.workers.control_setup import make_worker


def test_control_reference_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_control_query_scope_checks_nested_reference_sources', [{}]),
        ('test_control_query_scope_checks_plan_inputs_and_owner_identity', [{}]),
        ('test_worker_queries_require_the_explicit_parent_mission', [{}]),
        ('test_bound_verification_does_not_default_to_an_unselected_active_mission', [{}]),
        ('test_preflight_is_not_a_worker_read_even_for_a_scoped_plan', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('control_reference_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    worker = make_worker(tmp_path)
                    if case_id == 'test_control_query_scope_checks_nested_reference_sources':
                        worker["role"] = "researcher"
                        outside = tmp_path.parent / (tmp_path.name + "-source.txt")
                        outside.write_text("fictional source", encoding="utf-8")
                        digest = hashlib.sha256(outside.read_bytes()).hexdigest()
                        bundle = tmp_path / "references.json"
                        bundle.write_text(json.dumps({"schema": 1, "sources": [{"path": str(outside), "sha256": digest}]}), encoding="utf-8")
                        arguments = ["reference", "show", "--input", str(bundle), "--runtime", "codex", "--mission", "garden", "--project", worker["cwd"]]
                        assert not verification.control_read(str(verification.UNIFIED), arguments, worker)
                        worker["readOperations"] = {"sources": {str(outside.resolve()): digest}}
                        assert verification.control_read(str(verification.UNIFIED), arguments, worker)
                    if case_id == 'test_control_query_scope_checks_plan_inputs_and_owner_identity':
                        worker["role"] = "researcher"
                        outside = tmp_path.parent / (tmp_path.name + "-input.txt")
                        outside.write_text("fictional input", encoding="utf-8")
                        plan = tmp_path / "preview-plan.json"
                        plan.write_text(json.dumps({"inputs": [str(outside)], "commands": []}), encoding="utf-8")
                        arguments = ["preflight", "Q1", "--plan", str(plan), "--runtime", "codex"]
                        assert not verification.control_read(str(verification.UNIFIED), arguments, worker)
                        for extra in (["--project", str(tmp_path.parent)], ["--mission", "other"], ["--runtime", "claude"]):
                            assert not verification.control_read(str(verification.UNIFIED), ["mission", "context", *extra], worker)
                    if case_id == 'test_worker_queries_require_the_explicit_parent_mission':
                        worker["role"] = "researcher"
                        prefix = f'"{sys.executable}" "{verification.UNIFIED}" mission context --runtime codex --project "{worker["cwd"]}"'
                        assert "explicit --mission garden" in context.denial(payload(worker, prefix))
                        assert context.denial(payload(worker, prefix + " --mission garden")) == ""
                        assert "explicit --mission garden" in context.denial(payload(worker, prefix + " --mission different"))
                        root_context = f'"{sys.executable}" "{verification.UNIFIED}" context --runtime codex'
                        assert "mission context" in context.denial(payload(worker, root_context))
                    if case_id == 'test_bound_verification_does_not_default_to_an_unselected_active_mission':
                        value = command(worker, True).replace(" --mission garden", "")
                        assert "explicit --mission garden" in context.denial(payload(worker, value))
                    if case_id == 'test_preflight_is_not_a_worker_read_even_for_a_scoped_plan':
                        from chef.verification import plan

                        worker["role"] = "researcher"
                        checker = tmp_path.parent / (tmp_path.name + "-checker.py")
                        checker.write_text("print('fictional checker')", encoding="utf-8")
                        path = tmp_path / "plan.json"
                        path.write_text(json.dumps({"inputs": [], "commands": [{"argv": [sys.executable, str(checker)]}]}), encoding="utf-8")
                        monkeypatch.setattr(plan, "command_runtime", lambda *_: pytest.fail("worker preflight inspected executable inputs"))
                        value = f'"{sys.executable}" "{verification.UNIFIED}" preflight Q1 --plan "{path}" --runtime codex --mission garden'
                        assert "parent must preflight" in context.denial(payload(worker, value))
                        assert not readonly_arguments(["preflight", "Q1", "--plan", str(path)], unified=True)


def test_control_reference_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_config_inspection_with_initialization_is_not_a_worker_read', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('control_reference_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    worker = make_worker(tmp_path)
                    if case_id == 'test_config_inspection_with_initialization_is_not_a_worker_read':
                        from chef.workers import role_settings

                        worker["role"] = "researcher"
                        monkeypatch.setattr(role_settings, "ensure_global", lambda **_: pytest.fail("worker initialized global configuration"))
                        value = f'"{sys.executable}" "{verification.UNIFIED}" config show --runtime codex'
                        assert "request it from the parent" in context.denial(payload(worker, value))
