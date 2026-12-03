import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pytest
from chef.guards import allow_once as broker
from chef.guards import mission
from chef.guards.contracts import Active
from tests.paths import PLUGIN_ROOT
from tests.support import scenario

from tests.unit.test_shared_allow_once import make_invocation, invocation, use, token



def test_shared_approval_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_each_participant_acknowledges_once_in_either_order', [{'first': first, 'second': second} for first, second in [('chef-mission', 'alpha'), ('alpha', 'chef-mission')]]),
        ('test_preserves_unconsumed_lines_exactly', [{}]),
        ('test_first_line_preserves_bom_on_remaining_document', [{}]),
        ('test_native_id_aliases', [{'key': key} for key in ['tool_use_id', 'tool_call_id', 'call_id']]),
        ('test_unsafe_identity_never_consumes', [{'case': case} for case in ['missing', 'conflict', 'empty', 'owner', 'agent', 'worker', 'runtime', 'active']]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('shared_approval_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    invocation = make_invocation(tmp_path)
                    if case_id == 'test_each_participant_acknowledges_once_in_either_order':
                        first = values['first']
                        second = values['second']
                        assert use(invocation, first)
                        assert token(invocation).read_bytes() == b""
                        assert use(invocation, second)
                        with pytest.raises(broker.SharedAllowOnceError, match="already consumed"):
                            use(invocation, first)
                        with pytest.raises(broker.SharedAllowOnceError, match="already consumed"):
                            use(invocation, second)
                    if case_id == 'test_preserves_unconsumed_lines_exactly':
                        command = invocation[2]["tool_input"]["command"].encode()
                        original = b"\xef\xbb\xbf  widget inspect\r\n\r\n" + command + b"\nwidget status  \r\n"
                        token(invocation).write_bytes(original)
                        assert use(invocation)
                        assert token(invocation).read_bytes() == original.replace(command + b"\n", b"", 1)
                    if case_id == 'test_first_line_preserves_bom_on_remaining_document':
                        command = invocation[2]["tool_input"]["command"].encode()
                        token(invocation).write_bytes(b"\xef\xbb\xbf" + command + b"\r\n widget inspect\r\n")
                        assert use(invocation)
                        assert token(invocation).read_bytes() == b"\xef\xbb\xbf widget inspect\r\n"
                    if case_id == 'test_native_id_aliases':
                        key = values['key']
                        payload = invocation[2]
                        payload[key] = payload.pop("tool_use_id")
                        assert use(invocation)
                    if case_id == 'test_unsafe_identity_never_consumes':
                        case = values['case']
                        payload = invocation[2]
                        before = token(invocation).read_bytes()
                        options = {}
                        if case == "missing":
                            payload.pop("tool_use_id")
                        elif case == "conflict":
                            payload["call_id"] = "different-id"
                        elif case == "empty":
                            payload["tool_use_id"] = ""
                        elif case == "owner":
                            payload["session_id"] = "another-owner"
                        elif case == "agent":
                            payload["agent_id"] = "child"
                        elif case == "worker":
                            payload["han_worker"] = True
                        elif case == "runtime":
                            payload["han_runtime"] = "grok"
                        else:
                            mission.write_active(invocation[0], invocation[1]._replace(opened_at="later"))
                        with pytest.raises(broker.SharedAllowOnceError):
                            use(invocation, **options)
                        assert token(invocation).read_bytes() == before


def test_shared_approval_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_receipt_conflict_denies_even_with_new_approval_line', [{'field': field} for field in ['command', 'cwd', 'shell', 'config']]),
        ('test_new_call_id_cannot_reuse_receipt', [{}]),
        ('test_compound_marker_and_uninspectable_wrapper_fail_closed', [{'command': command} for command in ['widget inspect; widget inspect', 'echo han-mission close m-demo', 'env --chdir other widget inspect']]),
        ('test_multiline_never_consumes_individual_approval_lines', [{}]),
        ('test_receipt_publish_failure_does_not_restore_consumed_approval', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('shared_approval_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    invocation = make_invocation(tmp_path)
                    if case_id == 'test_receipt_conflict_denies_even_with_new_approval_line':
                        field = values['field']
                        assert use(invocation)
                        state, active, payload, config = invocation
                        if field == "command":
                            payload["tool_input"]["command"] = "widget publish --draft 18"
                        elif field == "cwd":
                            payload["tool_input"]["workdir"] = str(state)
                        elif field == "shell":
                            payload["tool_name"] = "PowerShell"
                        else:
                            config["feature"] = "changed"
                        token(invocation).write_text(payload["tool_input"]["command"] + "\n", encoding="utf-8")
                        before = token(invocation).read_bytes()
                        with pytest.raises(broker.SharedAllowOnceError, match="context changed"):
                            use(invocation, "alpha")
                        assert token(invocation).read_bytes() == before
                    if case_id == 'test_new_call_id_cannot_reuse_receipt':
                        assert use(invocation)
                        invocation[2]["tool_use_id"] = "next-call"
                        assert use(invocation, "alpha") is False
                    if case_id == 'test_compound_marker_and_uninspectable_wrapper_fail_closed':
                        command = values['command']
                        invocation[2]["tool_input"]["command"] = command
                        token(invocation).write_text(command + "\n", encoding="utf-8")
                        with pytest.raises(broker.SharedAllowOnceError):
                            use(invocation)
                    if case_id == 'test_multiline_never_consumes_individual_approval_lines':
                        command = "widget inspect\nwidget status"
                        invocation[2]["tool_input"]["command"] = command
                        token(invocation).write_text(command + "\n", encoding="utf-8")
                        before = token(invocation).read_bytes()
                        assert use(invocation) is False
                        assert token(invocation).read_bytes() == before
                    if case_id == 'test_receipt_publish_failure_does_not_restore_consumed_approval':
                        def failed(*_args, **_kwargs):
                            raise OSError("fixture publication failure")

                        monkeypatch.setattr(broker, "atomic_write_json", failed)
                        with pytest.raises(broker.SharedAllowOnceError, match="fixture publication"):
                            use(invocation)
                        assert token(invocation).read_bytes() == b""
                        assert use(invocation, "alpha") is False


def test_shared_approval_3(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_unrelated_normal_commands_need_no_approval_or_id', [{}]),
        ('test_native_exec_and_powershell_have_same_shell_context', [{}]),
        ('test_command_alias_must_match_supplied_command', [{}]),
        ('test_unsupported_or_conflicting_shell_cannot_consume', [{'shell': shell} for shell in ['cmd.exe', 'fish', 'unknown-shell', 7]]),
        ('test_malformed_opt_in_denies', [{'participants': participants} for participants in [[], ['chef-mission'], ['alpha', 'beta'], ['chef-mission', 'alpha', 'alpha'], 'alpha']]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('shared_approval_3', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    invocation = make_invocation(tmp_path)
                    if case_id == 'test_unrelated_normal_commands_need_no_approval_or_id':
                        assert use(invocation)
                        payload = invocation[2]
                        payload.pop("tool_use_id")
                        payload["tool_input"]["command"] = "widget inspect; widget status"
                        assert use(invocation, "alpha") is False
                        payload["tool_use_id"] = "ordinary-call"
                        assert use(invocation, "alpha") is False
                    if case_id == 'test_native_exec_and_powershell_have_same_shell_context':
                        state, active, payload, config = invocation
                        active = active._replace(runtime="codex")
                        mission.write_active(state, active)
                        fixture = state, active, payload, config
                        payload.update(han_runtime="codex", tool_name="exec_command")
                        payload["tool_input"]["shell"] = "pwsh.exe"
                        assert use(fixture)
                        payload["tool_name"] = "PowerShell"
                        assert use(fixture, "alpha")
                    if case_id == 'test_command_alias_must_match_supplied_command':
                        invocation[2]["tool_input"]["cmd"] = "widget inspect"
                        with pytest.raises(broker.SharedAllowOnceError, match="conflicting command"):
                            use(invocation)
                    if case_id == 'test_unsupported_or_conflicting_shell_cannot_consume':
                        shell = values['shell']
                        invocation[2]["tool_input"]["shell"] = shell
                        before = token(invocation).read_bytes()
                        with pytest.raises(broker.SharedAllowOnceError):
                            use(invocation)
                        assert token(invocation).read_bytes() == before
                    if case_id == 'test_malformed_opt_in_denies':
                        participants = values['participants']
                        with pytest.raises(broker.SharedAllowOnceError):
                            use(invocation, participants=participants)


def test_shared_approval_4(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_adapter_context_is_deep_canonical_copy', [{}]),
        ('test_authority_bytes_bound_to_receipt', [{}]),
        ('test_invalid_authority_files_fail_closed', [{'files': files} for files in [['relative.json'], ['/missing-policy.json'], ['/one'] * 9, 'policy']]),
        ('test_duplicate_authority_files_fail_closed', [{}]),
        ('test_relative_directory_normalization_is_idempotent_and_keeps_owner_context', [{'field': field} for field in ['cwd', 'workdir']]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('shared_approval_4', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    invocation = make_invocation(tmp_path)
                    if case_id == 'test_adapter_context_is_deep_canonical_copy':
                        config = invocation[3]
                        copied = broker.shared_once_context(config)
                        assert copied["adapter"] == config and copied["adapter"] is not config
                        copied["adapter"]["guard"]["allowOnceParticipants"].append("beta")
                        assert copied["adapter"] != config
                    if case_id == 'test_authority_bytes_bound_to_receipt':
                        state, active, payload, config = invocation
                        authority = state / "policy.json"
                        authority.write_text('{"policy":1}', encoding="utf-8")
                        config["guard"]["allowOnceAuthorityFiles"] = [str(authority)]
                        assert use(invocation, config=broker.shared_once_context(config))
                        authority.write_text('{"policy":2}', encoding="utf-8")
                        with pytest.raises(broker.SharedAllowOnceError, match="context changed"):
                            use(invocation, "alpha", config=broker.shared_once_context(config))
                    if case_id == 'test_invalid_authority_files_fail_closed':
                        files = values['files']
                        with pytest.raises(broker.SharedAllowOnceError):
                            broker.shared_once_context({"guard": {"allowOnceAuthorityFiles": files}})
                    if case_id == 'test_duplicate_authority_files_fail_closed':
                        authority = tmp_path / "policy.json"
                        authority.write_text("{}", encoding="utf-8")
                        with pytest.raises(broker.SharedAllowOnceError, match="duplicate"):
                            broker.shared_once_context({"guard": {"allowOnceAuthorityFiles": [str(authority), str(authority)]}})
                    if case_id == 'test_relative_directory_normalization_is_idempotent_and_keeps_owner_context':
                        field = values['field']
                        payload = invocation[2]
                        payload["tool_input"][field] = "nested"
                        first = broker.normalize_shared_payload(payload)
                        second = broker.normalize_shared_payload(first)
                        resolved = mission.question_write_guard.resolved_payload(first)
                        assert first == second == resolved
                        assert first["cwd"] == os.path.normcase(str(Path(payload["cwd"]) / "nested"))
                        assert first["han_origin_cwd"] == payload["cwd"]
                        assert "cwd" not in first["tool_input"]


def test_shared_approval_5(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_malformed_receipt_fails_closed', [{'broken': broken} for broken in [[], {'context': {}, 'participants': []}]]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('shared_approval_5', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    invocation = make_invocation(tmp_path)
                    if case_id == 'test_malformed_receipt_fails_closed':
                        broken = values['broken']
                        assert use(invocation)
                        receipt = next((token(invocation).parent / "allow-once.receipts").glob("*.json"))
                        receipt.write_text(json.dumps(broken), encoding="utf-8")
                        with pytest.raises(broker.SharedAllowOnceError):
                            use(invocation, "alpha")
