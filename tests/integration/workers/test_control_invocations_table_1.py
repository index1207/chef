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
from tests.support import scenario
from tests.integration.workers.control_setup import make_worker




def test_owner_control_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_every_worker_read_binds_all_execution_selectors', [{'unified': unified, 'runtime': runtime, 'operation': operation} for unified in [False, True] for runtime in ['claude', 'codex', 'grok', 'hermes'] for operation in WORKER_READ_COMMANDS]),
        ('test_worker_read_table_covers_the_complete_handler_catalogue', [{}]),
        ('test_allowed_owner_namespace_selects_the_same_adapter_as_execution', [{'unified': unified, 'runtime': runtime} for unified in [False, True] for runtime in ['claude', 'codex', 'grok', 'hermes']]),
        ('test_active_is_parent_only_even_with_an_explicit_mission', [{'unified': unified} for unified in [False, True]]),
        ('test_verification_uses_the_same_explicit_owner_contract', [{'unified': unified, 'runtime': runtime} for unified in [False, True] for runtime in ['claude', 'codex', 'grok', 'hermes']]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('owner_control_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    worker = make_worker(tmp_path)
                    if case_id == 'test_every_worker_read_binds_all_execution_selectors':
                        unified = values['unified']
                        runtime = values['runtime']
                        operation = values['operation']
                        worker["role"] = "researcher"
                        worker["owner"]["runtime"] = runtime
                        (tmp_path / "draft.json").write_text("{}", encoding="utf-8")
                        (tmp_path / "references.json").write_text('{"sources":[]}', encoding="utf-8")
                        (tmp_path / "state/garden/draft.json").write_text("{}", encoding="utf-8")
                        nested = tmp_path / "nested"
                        nested.mkdir()
                        # Discovery must not silently consume either another cwd or Claude's host env.
                        from chef.guards.adapters import adapter_relatives

                        nested_adapter = nested.joinpath(*adapter_relatives(runtime)[0])
                        nested_adapter.parent.mkdir(parents=True)
                        nested_adapter.write_text("{}", encoding="utf-8")
                        other = tmp_path / "other"
                        other.mkdir()
                        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(other))
                        (tmp_path / "state/ACTIVE").write_text("other-mission", encoding="utf-8")
                        script = verification.UNIFIED if unified else verification.LEGACY
                        selectors = owner_arguments(worker)
                        # Absolute scope inputs keep the invocation's cwd independent of file lookup.
                        operation = [str(tmp_path / value) if value in ("draft.json", "references.json") else value for value in operation]
                        if operation[:2] == ["document", "check"]:
                            operation[2] = str(tmp_path / "state/garden/draft.json")
                        args = read_arguments(operation, selectors, unified)
                        assert verification.control_read(str(script), args, worker, cwd=str(nested))
                        for offset in (0, 2, 4):
                            missing = selectors[:offset] + selectors[offset + 2:]
                            assert not verification.control_read(str(script), read_arguments(operation, missing, unified), worker, cwd=str(nested))
                            wrong = selectors.copy()
                            wrong[offset + 1] = str(nested) if offset == 0 else wrong_selector(worker, selectors[offset])
                            assert not verification.control_read(str(script), read_arguments(operation, wrong, unified), worker, cwd=str(nested))
                            duplicate = selectors + selectors[offset:offset + 2]
                            assert not verification.control_read(str(script), read_arguments(operation, duplicate, unified), worker, cwd=str(nested))
                    if case_id == 'test_worker_read_table_covers_the_complete_handler_catalogue':
                        from chef.mission import state

                        covered = {state.readonly_request(operation, unified=True).handler for operation in WORKER_READ_COMMANDS}
                        allowed = {handler for name, handler in vars(state).items()
                                   if name.startswith("cmd_") and state.worker_read_handler(SimpleNamespace(handler=handler))}
                        assert covered == allowed
                    if case_id == 'test_allowed_owner_namespace_selects_the_same_adapter_as_execution':
                        unified = values['unified']
                        runtime = values['runtime']
                        from chef.guards.adapters import adapter_relatives
                        from chef.infrastructure import configuration

                        worker["owner"]["runtime"] = runtime
                        nested, other = tmp_path / "nested", tmp_path / "other"
                        for project in (tmp_path, nested, other):
                            adapter = project.joinpath(*adapter_relatives(runtime)[0])
                            adapter.parent.mkdir(parents=True)
                            adapter.write_text("{}", encoding="utf-8")
                        monkeypatch.chdir(nested)
                        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(other))
                        script = verification.UNIFIED if unified else verification.LEGACY
                        arguments = read_arguments(["context"], owner_arguments(worker), unified)
                        assert verification.control_read(str(script), arguments, worker, cwd=str(nested))
                        namespace = verification._read_request(str(script), arguments)
                        located = configuration.locate(namespace.project, namespace.runtime)
                        assert located.project == str(tmp_path)
                        assert located.adapter_path == str(tmp_path.joinpath(*adapter_relatives(runtime)[0]))
                        assert os.environ["CLAUDE_PROJECT_DIR"] == str(other)
                        relative = arguments.copy()
                        relative[relative.index("--project") + 1] = "."
                        assert not verification.control_read(str(script), relative, worker, cwd=str(nested))
                    if case_id == 'test_active_is_parent_only_even_with_an_explicit_mission':
                        unified = values['unified']
                        from chef.mission import state

                        (tmp_path / "state/ACTIVE").write_text("other-mission", encoding="utf-8")
                        operation = ["mission", "active"] if unified else ["active"]
                        args = operation + owner_arguments(worker) if unified else owner_arguments(worker) + operation
                        script = verification.UNIFIED if unified else verification.LEGACY
                        assert not verification.control_read(str(script), args, worker)
                        # The ordinary CLI retains its standalone ACTIVE query.
                        assert state.readonly_handler(state.build_parser().parse_args(["active"]))
                    if case_id == 'test_verification_uses_the_same_explicit_owner_contract':
                        unified = values['unified']
                        runtime = values['runtime']
                        worker["owner"]["runtime"] = runtime
                        selectors = owner_arguments(worker)
                        operation = ["verify", "Q1", "--plan", worker["owner"]["verification"]["path"]]
                        script = verification.UNIFIED if unified else verification.LEGACY
                        arguments = operation + selectors if unified else selectors + operation
                        assert verification.permitted(str(script), arguments, worker)
                        for offset in (0, 2, 4):
                            missing = selectors[:offset] + selectors[offset + 2:]
                            args = operation + missing if unified else missing + operation
                            assert not verification.permitted(str(script), args, worker)
                            wrong = selectors.copy()
                            wrong[offset + 1] = wrong_selector(worker, selectors[offset])
                            args = operation + wrong if unified else wrong + operation
                            assert not verification.permitted(str(script), args, worker)
                            duplicate = selectors + selectors[offset:offset + 2]
                            args = operation + duplicate if unified else duplicate + operation
                            assert not verification.permitted(str(script), args, worker)
                        for extra in (["--force", "true"], ["--plan", operation[-1]]):
                            assert not verification.permitted(str(script), arguments + extra, worker)
                        relative = arguments.copy()
                        relative[relative.index("--plan") + 1] = "state/garden/plan.json"
                        assert not verification.permitted(str(script), relative, worker)
                        relative = arguments.copy()
                        relative[relative.index("--project") + 1] = "."
                        assert not verification.permitted(str(script), relative, worker)


def test_owner_control_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_bound_verification_and_null_stdin_remain_allowed', [{'unified': unified} for unified in [False, True]]),
        ('test_verifier_exception_cannot_authorize_a_shell_tail', [{'suffix': suffix} for suffix in [' && echo extra', '; echo extra', ' | cat', ' > result.txt', ' < input.txt', ' 2>&1', ' $(echo extra)']]),
        ('test_binding_failure_is_distinct_from_role_failure', [{}]),
        ('test_verifier_does_not_gain_other_mission_mutations', [{}]),
        ('test_generated_invocation_is_exact_and_revoked_with_its_binding', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('owner_control_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    worker = make_worker(tmp_path)
                    if case_id == 'test_bound_verification_and_null_stdin_remain_allowed':
                        unified = values['unified']
                        value = command(worker, unified)
                        assert context.denial(payload(worker, value)) == ""
                        assert context.denial(payload(worker, value + " < /dev/null")) == ""
                    if case_id == 'test_verifier_exception_cannot_authorize_a_shell_tail':
                        suffix = values['suffix']
                        assert "unsupported shell syntax" in context.denial(payload(worker, command(worker) + suffix))
                    if case_id == 'test_binding_failure_is_distinct_from_role_failure':
                        value = command(worker, True)
                        assert "assigned unit" in context.denial(payload(worker, value.replace("verify Q1", "verify Q2")))
                        assert "duplicate" in context.denial(payload(worker, value + " --runtime codex"))
                        worker["owner"]["verification"]["sha256"] = "0" * 64
                        assert "plan changed" in context.denial(payload(worker, value))
                    if case_id == 'test_verifier_does_not_gain_other_mission_mutations':
                        value = f'"{sys.executable}" "{verification.UNIFIED}" complete Q1 --runtime codex'
                        assert context.denial(payload(worker, value))
                        worker["role"] = "researcher"
                        assert "cannot change mission" in context.denial(payload(worker, command(worker)))
                    if case_id == 'test_generated_invocation_is_exact_and_revoked_with_its_binding':
                        argv = verification.invocation(worker)
                        authority = read_operations.entrypoint(worker)
                        assert argv[:2] == [authority["python"], authority["path"]]
                        assert verification.permitted(argv[1], argv[2:], worker)
                        assert not any(value in ("<", "/dev/null") for value in argv)
                        worker["owner"]["verification"]["sha256"] = "0" * 64
                        with pytest.raises(ValueError, match="plan changed"):
                            verification.invocation(worker)


def test_owner_control_3(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_native_and_legacy_reads_share_registered_reference_scope', [{}]),
        ('test_registered_query_does_not_use_the_general_state_mutation_exception', [{}]),
        ('test_actual_native_input_fields_reach_the_same_control_policy', [{'runtime': runtime} for runtime in ['claude', 'codex', 'grok']]),
        ('test_worker_denial_emits_only_valid_native_pretool_fields', [{'runtime': runtime} for runtime in ['claude', 'codex', 'grok']]),
        ('test_worker_internal_error_is_a_valid_native_denial', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('owner_control_3', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    worker = make_worker(tmp_path)
                    if case_id == 'test_native_and_legacy_reads_share_registered_reference_scope':
                        worker["role"] = "researcher"
                        outside = tmp_path.parent / (tmp_path.name + "-reference.txt")
                        outside.write_text("fictional reference", encoding="utf-8")
                        native = {"han_worker": worker, "cwd": worker["cwd"], "tool_name": "Read",
                                  "tool_input": {"file_path": str(outside)}}
                        legacy = payload(worker, f'Get-Content -LiteralPath "{outside}"', "PowerShell")
                        assert "read scope" in context.denial(native)
                        assert "read scope" in context.denial(legacy)
                        worker["readOperations"] = {"sources": {str(outside.resolve()): hashlib.sha256(outside.read_bytes()).hexdigest()}}
                        assert context.denial(native) == ""
                        assert context.denial(legacy) == ""
                    if case_id == 'test_registered_query_does_not_use_the_general_state_mutation_exception':
                        worker["role"] = "researcher"
                        executable = worker["readOperations"]["entrypoint"]["python"]
                        value = f'"{executable}" "{verification.UNIFIED}" query exists --path optional.txt'
                        assert context.denial(payload(worker, value)) == ""
                        assert "read query" in context.denial(payload(worker, value + " && echo extra"))
                    if case_id == 'test_actual_native_input_fields_reach_the_same_control_policy':
                        runtime = values['runtime']
                        worker["backend"] = runtime
                        monkeypatch.setattr(context, "read", lambda: worker)
                        monkeypatch.setenv(context.ENV, "fixture")
                        value = command(worker, True) + " && echo extra"
                        if runtime == "grok":
                            native = {"hookEventName": "pre_tool_use", "sessionId": "child", "cwd": worker["cwd"],
                                      "toolName": "run_terminal_command", "toolInput": {"command": value, "shell": "bash"}}
                        else:
                            native = {"hook_event_name": "PreToolUse", "session_id": "child", "cwd": worker["cwd"],
                                      "tool_name": "Bash", "tool_input": {"command": value, "shell": "bash"}}
                        normalized = hooks.normalize_payload(native, runtime)
                        assert "unsupported shell syntax" in context.denial(normalized)
                    if case_id == 'test_worker_denial_emits_only_valid_native_pretool_fields':
                        runtime = values['runtime']
                        worker["backend"] = runtime
                        worker["role"] = "researcher"
                        monkeypatch.setattr(context, "read", lambda: worker)
                        monkeypatch.setenv(context.ENV, "fixture")
                        native = {"hook_event_name": "PreToolUse", "session_id": "child", "cwd": worker["cwd"],
                                  "tool_name": "Write", "tool_input": {"file_path": "output.txt", "content": "fiction"}}
                        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(native).encode("utf-8"))))
                        output = io.StringIO()
                        monkeypatch.setattr(sys, "stdout", output)
                        assert mission.main(runtime) == 0
                        result = json.loads(output.getvalue())
                        assert set(result) <= {"systemMessage", "hookSpecificOutput"}
                        specific = result["hookSpecificOutput"]
                        assert set(specific) == {"hookEventName", "permissionDecision", "permissionDecisionReason"}
                        assert specific["hookEventName"] == "PreToolUse" and specific["permissionDecision"] == "deny"
                    if case_id == 'test_worker_internal_error_is_a_valid_native_denial':
                        monkeypatch.setenv(context.ENV, "fixture")
                        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"not json")))
                        output = io.StringIO()
                        monkeypatch.setattr(sys, "stdout", output)
                        assert mission.main("claude") == 0
                        result = json.loads(output.getvalue())
                        assert "decision" not in result and "reason" not in result
                        assert result["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_owner_control_4(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_state_read_policy_uses_the_execution_parser', [{'arguments': arguments} for arguments in [['status', '--runtime', 'codex'], ['unit', 'list', '--status', 'doing'], ['question', 'check'], ['reference', 'show', '--input', 'references.json']]]),
        ('test_state_read_policy_rejects_mutation_or_invalid_options', [{'arguments': arguments} for arguments in [['unit', 'set', 'Q1', '--status', 'done'], ['mission', 'set', '--state', 'done'], ['unit', 'list', '--state', 'done'], ['status', '--runtime', 'unsupported'], ['question', 'check', '--approval', 'approved'], ['--help']]]),
        ('test_unified_control_reads_share_cli_argument_validation', [{'arguments': arguments, 'expected': expected} for arguments, expected in [(['context', '--runtime', 'claude', '--json'], True), (['context', '--runtime', 'invalid'], False), (['context', '--runtime', 'codex', '--repair'], False), (['context', '--runtime', 'codex', '--help'], False), (['mission', 'context', '--runtime', 'grok'], True), (['mission', 'set', '--state', 'done'], False), (['config', 'show', '--runtime', 'codex', '--role', 'researcher', '--stage', 'initial'], False), (['config', 'show', '--runtime', 'invalid'], False), (['config', 'sync-native', '--runtime', 'codex'], False), (['config', 'show', '--repair'], False)]]),
        ('test_read_workers_cannot_gain_python_execution_through_control_queries', [{'options': options} for options in ['"-cprint(123)"', '-mmodule', '-X presite=module']]),
        ('test_read_workers_reject_a_fake_interpreter_even_with_a_real_control_script', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('owner_control_4', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    worker = make_worker(tmp_path)
                    if case_id == 'test_state_read_policy_uses_the_execution_parser':
                        arguments = values['arguments']
                        assert readonly_arguments(arguments, unified=True)
                    if case_id == 'test_state_read_policy_rejects_mutation_or_invalid_options':
                        arguments = values['arguments']
                        assert not readonly_arguments(arguments, unified=True)
                        assert capsys.readouterr().out == ""
                    if case_id == 'test_unified_control_reads_share_cli_argument_validation':
                        arguments = values['arguments']
                        expected = values['expected']
                        assert verification.control_read(str(verification.UNIFIED), arguments) is expected
                    if case_id == 'test_read_workers_cannot_gain_python_execution_through_control_queries':
                        options = values['options']
                        worker["role"] = "researcher"
                        value = f'"{sys.executable}" {options} "{verification.UNIFIED}" context --runtime codex'
                        assert context.denial(payload(worker, value))
                    if case_id == 'test_read_workers_reject_a_fake_interpreter_even_with_a_real_control_script':
                        worker["role"] = "researcher"
                        fake = tmp_path / "python.exe"
                        fake.write_text("fictional executable", encoding="utf-8")
                        value = f'"{fake}" "{verification.UNIFIED}" context --runtime codex'
                        assert context.denial(payload(worker, value))


def test_owner_control_5(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_worker_read_classification_does_not_grant_generated_diff_writes', [{}]),
        ('test_control_query_input_files_require_the_same_reference_scope', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('owner_control_5', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    worker = make_worker(tmp_path)
                    if case_id == 'test_worker_read_classification_does_not_grant_generated_diff_writes':
                        worker["role"] = "reviewer-small"
                        arguments = ["review-scope", "Q1", "--runtime", "codex"]
                        assert not readonly_arguments(arguments, unified=True)
                        value = f'"{sys.executable}" "{verification.UNIFIED}" review-scope Q1 --runtime codex'
                        before = {str(path): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
                        assert context.denial(payload(worker, value))
                        assert {str(path): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before
                    if case_id == 'test_control_query_input_files_require_the_same_reference_scope':
                        worker["role"] = "researcher"
                        outside = tmp_path.parent / (tmp_path.name + "-draft.json")
                        outside.write_text('{"fiction":"draft"}', encoding="utf-8")
                        arguments = ["question", "preview", "--input", str(outside), "--runtime", "codex", "--mission", "garden", "--project", worker["cwd"]]
                        assert not verification.control_read(str(verification.UNIFIED), arguments, worker)
                        value = f'"{sys.executable}" "{verification.UNIFIED}" question preview --input "{outside}" --runtime codex --mission garden --project "{worker["cwd"]}"'
                        assert "control read scope" in context.denial(payload(worker, value))
                        worker["readOperations"] = {"sources": {str(outside.resolve()): hashlib.sha256(outside.read_bytes()).hexdigest()}}
                        assert context.denial(payload(worker, value)) == ""
