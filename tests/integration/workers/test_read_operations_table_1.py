import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
import pytest
from chef.workers import backends, read_operations as queries
from tests.integration.workers.read_setup import digest, worker, provider_settings
from tests.support import scenario
from tests.integration.workers.read_setup import make_worker




def test_scoped_query_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_read_exists_and_literal_search_preserve_unicode', [{}]),
        ('test_external_exact_reference_hash_is_frozen', [{}]),
        ('test_unregistered_parent_and_neighbor_reference_are_rejected', [{}]),
        ('test_ambiguous_or_unbounded_operations_are_rejected', [{'arguments': arguments} for arguments in [['read', '--path', 'chapter.txt', '--path', 'chapter.txt'], ['read', '--path', 'chapter.txt', '--limit', '0'], ['read', '--path', 'chapter.txt', '--limit', '1001'], ['read', '--path', 'chapter.txt', '--start', '0'], ['search', '--path', 'chapter.txt', '--text', ''], ['extension', '--provider', 'sample', '--request', '[]']]]),
        ('test_oversized_file_is_rejected', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('scoped_query_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    worker = make_worker(tmp_path)
                    if case_id == 'test_read_exists_and_literal_search_preserve_unicode':
                        result = queries.execute(worker, queries.parse(["read", "--path", "chapter.txt", "--start", "2", "--limit", "1"]))
                        assert result["lines"] == ["둘째 줄"] and result["truncated"]
                        assert not queries.execute(worker, queries.parse(["exists", "--path", "optional.txt"]))["exists"]
                        result = queries.execute(worker, queries.parse(["search", "--path", "chapter.txt", "--text", "줄", "--limit", "2"]))
                        assert [row["line"] for row in result["matches"]] == [1, 2] and result["truncated"]
                    if case_id == 'test_external_exact_reference_hash_is_frozen':
                        reference = tmp_path / "reference.txt"
                        reference.write_text("reference", encoding="utf-8")
                        worker["readOperations"] = queries.bind({"readOnlySources": {str(reference): digest(reference)}}, worker["cwd"])
                        assert queries.execute(worker, queries.parse(["read", "--path", str(reference)]))["lines"] == ["reference"]
                        reference.write_text("changed", encoding="utf-8")
                        with pytest.raises(ValueError, match="changed"):
                            queries.execute(worker, queries.parse(["read", "--path", str(reference)]))
                    if case_id == 'test_unregistered_parent_and_neighbor_reference_are_rejected':
                        outside = tmp_path / "outside.txt"
                        outside.write_text("outside")
                        for path in (str(outside), "../outside.txt"):
                            with pytest.raises(ValueError, match="outside"):
                                queries.execute(worker, queries.parse(["read", "--path", path]))
                    if case_id == 'test_ambiguous_or_unbounded_operations_are_rejected':
                        arguments = values['arguments']
                        with pytest.raises(ValueError):
                            queries.execute(worker, queries.parse(arguments))
                    if case_id == 'test_oversized_file_is_rejected':
                        Path(worker["cwd"], "large.txt").write_bytes(b"a" * (queries.MAX_BYTES + 1))
                        with pytest.raises(ValueError, match="1 MiB"):
                            queries.execute(worker, queries.parse(["read", "--path", "large.txt"]))


def test_scoped_query_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_tool_input_cannot_register_a_provider', [{}]),
        ('test_provider_binding_rejects_unbound_code_and_shell_interpreters', [{}]),
        ('test_provider_python_flags_are_literal_and_explicit', [{'flags': flags} for flags in [[], ['-B'], ['-I'], ['-I', '-B'], ['-B', '-I']]]),
        ('test_provider_rejects_unregistered_python_modes', [{'flags': flags} for flags in [['-c'], ['-m'], ['-cprint(1)'], ['-mexample'], ['-B', '-B'], ['-I', '-I'], ['-E'], ['-IB'], ['--']]]),
        ('test_legacy_query_command_still_rejects_empty_arguments', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('scoped_query_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    worker = make_worker(tmp_path)
                    if case_id == 'test_tool_input_cannot_register_a_provider':
                        with pytest.raises(ValueError, match="not registered"):
                            queries.execute(worker, queries.parse(["extension", "--provider", "new", "--request", '{"command":["anything"]}']))
                    if case_id == 'test_provider_binding_rejects_unbound_code_and_shell_interpreters':
                        script, settings = provider_settings(tmp_path)
                        settings["readOnlyQueries"]["catalog"]["authorityFiles"] = {}
                        with pytest.raises(ValueError, match="authorityFiles"):
                            queries.bind(settings, worker["cwd"])
                        settings["readOnlyQueries"]["catalog"]["command"] = [sys.executable, "-c", "print('arbitrary')"]
                        with pytest.raises(ValueError, match="Python query option"):
                            queries.bind(settings, worker["cwd"])
                    if case_id == 'test_provider_python_flags_are_literal_and_explicit':
                        flags = values['flags']
                        script, settings = provider_settings(tmp_path)
                        settings["readOnlyQueries"]["catalog"]["command"] = [sys.executable, *flags, str(script)]
                        bound = queries.bind(settings, worker["cwd"])
                        assert bound["queries"]["catalog"]["command"][1:] == [*flags, str(script)]
                    if case_id == 'test_provider_rejects_unregistered_python_modes':
                        flags = values['flags']
                        script, settings = provider_settings(tmp_path)
                        settings["readOnlyQueries"]["catalog"]["command"] = [sys.executable, *flags, str(script)]
                        with pytest.raises(ValueError, match="Python query option"):
                            queries.bind(settings, worker["cwd"])
                    if case_id == 'test_legacy_query_command_still_rejects_empty_arguments':
                        script, settings = provider_settings(tmp_path)
                        settings["readOnlyQueries"]["catalog"]["command"] = [sys.executable, str(script), ""]
                        with pytest.raises(ValueError, match="fixed argv"):
                            queries.bind(settings, worker["cwd"])


def test_scoped_query_3(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_query_descriptor_cannot_mix_execution_variants', [{'field': field} for field in ['command', 'run', 'env', 'environment', 'shell']]),
        ('test_query_descriptor_validation_does_not_silently_fall_back', [{'descriptor': descriptor} for descriptor in [{'entrypoint': 'relative.py'}, {'entrypoint': 'missing.py', 'shell': True}, {'entrypoint': 'missing.py', 'arguments': ['invalid\x00argument']}]]),
        ('test_query_requires_work_phase', [{}]),
        ('test_external_candidates_advertise_only_reachable_query_capabilities', [{'runtime': runtime} for runtime in ['claude', 'codex', 'grok']]),
        ('test_native_candidate_does_not_advertise_external_context_query', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('scoped_query_3', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    worker = make_worker(tmp_path)
                    if case_id == 'test_query_descriptor_cannot_mix_execution_variants':
                        field = values['field']
                        from chef.infrastructure import extension_host

                        script, _ = provider_settings(tmp_path)
                        registration = {"extension": extension_host.declaration(script), field: [sys.executable, str(script)]}
                        with pytest.raises(ValueError):
                            queries.bind({"readOnlyQueries": {"catalog": registration}}, worker["cwd"])
                    if case_id == 'test_query_descriptor_validation_does_not_silently_fall_back':
                        descriptor = values['descriptor']
                        with pytest.raises(ValueError):
                            queries.bind({"readOnlyQueries": {"catalog": {"extension": descriptor}}}, worker["cwd"])
                    if case_id == 'test_query_requires_work_phase':
                        worker["phase"] = "probe"
                        with pytest.raises(ValueError, match="execution phase"):
                            queries.execute(worker, queries.parse(["read", "--path", "chapter.txt"]))
                    if case_id == 'test_external_candidates_advertise_only_reachable_query_capabilities':
                        runtime = values['runtime']
                        _, settings = provider_settings(tmp_path)
                        monkeypatch.setattr(backends, "auth", lambda *_: None)
                        rows = backends.candidates({"workers": settings}, worker["cwd"], "researcher", allowed_runtimes=[runtime])
                        candidate, = rows
                        assert candidate["available"]
                        assert "read.file" in candidate["capabilities"]
                        assert ("query:catalog" in candidate["capabilities"]) is (runtime != "grok")
                    if case_id == 'test_native_candidate_does_not_advertise_external_context_query':
                        _, settings = provider_settings(tmp_path)
                        monkeypatch.setattr(backends, "auth", lambda *_: None)
                        candidate, = backends.candidates({"workers": settings}, worker["cwd"], "researcher", native="codex",
                                                         host_tools=["Read", "Bash"], allowed_runtimes=["codex"])
                        assert "read.file" in candidate["capabilities"]
                        assert "query:catalog" not in candidate["capabilities"]


def test_scoped_query_4(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_grok_read_roles_cannot_obtain_unadvertised_shell_access', [{'role': role} for role in ['researcher', 'code-reviewer', 'reviewer-small']]),
        ('test_exact_query_invocation_is_authorized', [{'tool': tool} for tool in ['Bash', 'PowerShell']]),
        ('test_query_does_not_accept_other_python_invocation_modes', [{'flags': flags} for flags in ['-I', '-B -B', '-cprint(1)', '-mexample', '-E']]),
        ('test_query_requires_a_new_frozen_entrypoint_binding', [{}]),
        ('test_query_rejects_dot_components_in_an_otherwise_registered_path', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('scoped_query_4', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    worker = make_worker(tmp_path)
                    if case_id == 'test_grok_read_roles_cannot_obtain_unadvertised_shell_access':
                        role = values['role']
                        config = {**backends.role_config("grok", role), "session": "00000000-0000-0000-0000-000000000001"}
                        argv = backends.command("grok", "/fictional/grok", role, config, worker["cwd"], tmp_path, {})
                        assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob"
                        assert "Bash" in argv[argv.index("--disallowed-tools") + 1].split(",")
                    if case_id == 'test_exact_query_invocation_is_authorized':
                        tool = values['tool']
                        python = worker["readOperations"]["entrypoint"]["python"]
                        command = f'"{python}" "{queries.SCRIPT}" query read --path chapter.txt'
                        if tool == "PowerShell":
                            command = "& " + command
                        payload = {"han_worker": worker, "tool_name": tool, "tool_input": {"command": command}}
                        assert queries.invocation_denial(payload) == ""
                        for suffix in (" && echo extra", " > output.txt", " < input.txt", " | echo extra"):
                            payload["tool_input"]["command"] = command + suffix
                            assert queries.invocation_denial(payload)
                    if case_id == 'test_query_does_not_accept_other_python_invocation_modes':
                        flags = values['flags']
                        command = f'"{sys.executable}" {flags} "{queries.SCRIPT}" query read --path chapter.txt'
                        payload = {"han_worker": worker, "tool_name": "PowerShell", "tool_input": {"command": command}}
                        assert queries.invocation_denial(payload) != ""
                    if case_id == 'test_query_requires_a_new_frozen_entrypoint_binding':
                        worker["readOperations"].pop("entrypoint")
                        command = f'"{sys.executable}" "{queries.SCRIPT}" query read --path chapter.txt'
                        payload = {"han_worker": worker, "tool_name": "PowerShell", "tool_input": {"command": command}}
                        assert "start a new worker" in queries.invocation_denial(payload)
                    if case_id == 'test_query_rejects_dot_components_in_an_otherwise_registered_path':
                        binding = worker["readOperations"]["entrypoint"]
                        script = Path(binding["path"])
                        alias = str(script.parent) + "/./" + script.name
                        payload = {"han_worker": worker, "tool_name": "PowerShell",
                                   "tool_input": {"command": f'"{binding["python"]}" "{alias}" query read --path chapter.txt'}}
                        assert queries.invocation_denial(payload)


def test_scoped_query_5(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_cli_validates_context_instead_of_accepting_scope_flags', [{}]),
        ('test_native_reads_use_the_workspace_scope', [{'tool': tool, 'inputs': inputs} for tool, inputs in [('Read', {'file_path': 'chapter.txt'}), ('Read', {'path': 'chapter.txt'}), ('Grep', {'pattern': '줄'}), ('Glob', {'pattern': '**/*.txt'})]]),
        ('test_native_glob_cannot_escape_with_its_pattern', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('scoped_query_5', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    worker = make_worker(tmp_path)
                    if case_id == 'test_cli_validates_context_instead_of_accepting_scope_flags':
                        from chef.workers import context

                        monkeypatch.setattr(context, "read", lambda: worker)
                        assert queries.main(["read", "--path", "chapter.txt"]) == 0
                        output = capsys.readouterr().out
                        assert output.isascii()
                        assert json.loads(output)["lines"] == ["첫째 줄", "둘째 줄", "마지막 줄"]
                        assert queries.main(["read", "--path", "../outside", "--project", "../"]) == 1
                        assert not json.loads(capsys.readouterr().out)["ok"]
                    if case_id == 'test_native_reads_use_the_workspace_scope':
                        tool = values['tool']
                        inputs = values['inputs']
                        payload = {"han_worker": worker, "cwd": worker["cwd"], "tool_name": tool, "tool_input": inputs}
                        assert queries.native_read_denial(payload) == ""
                        payload["tool_input"] = {**inputs, "path": "../outside"}
                        assert queries.native_read_denial(payload)
                    if case_id == 'test_native_glob_cannot_escape_with_its_pattern':
                        payload = {"han_worker": worker, "tool_name": "Glob", "tool_input": {"pattern": "../*.txt"}}
                        assert queries.native_read_denial(payload)
