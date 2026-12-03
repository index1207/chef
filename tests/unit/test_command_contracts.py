"""Literal command contracts do not silently discard executable shell syntax."""

import os
import sys

import pytest

from chef.guards.commands import classify_unified, single_command_tokens, single_control_invocation




















@pytest.mark.skipif(os.name == "nt", reason="POSIX owned launcher contract")
def test_owned_chef_python_aliases_preserve_interpreter_identity(tmp_path, monkeypatch):
    from chef.infrastructure.python import python_environment

    environment = python_environment(cache_root=tmp_path / "interpreters")
    monkeypatch.setenv("CHEF_WORKER_CONTEXT", str(tmp_path / "context.json"))
    monkeypatch.setenv("PATH", environment["PATH"])
    assert single_control_invocation("python -B chef_cli.py context --runtime codex") == (
        "chef_cli.py", ["context", "--runtime", "codex"])


@pytest.mark.skipif(os.name == "nt", reason="POSIX owned launcher contract")
def test_identical_launcher_outside_the_fixed_alias_directories_is_not_authority(tmp_path):
    from chef.guards.commands import trusted_python
    from chef.infrastructure.python import python_environment

    environment = python_environment(cache_root=tmp_path / "unregistered-cache")
    alias = environment["PATH"].split(os.pathsep)[0] + "/python"
    assert not trusted_python(alias)


@pytest.mark.parametrize("link_kind", ["hard", "symbolic"])
def test_same_inode_does_not_grant_an_unregistered_literal_path(tmp_path, link_kind):
    from chef.infrastructure.paths import same_literal_path, same_path

    original, alias = tmp_path / "original", tmp_path / "alias"
    original.write_text("fixed authority", encoding="utf-8")
    try:
        if link_kind == "hard":
            os.link(original, alias)
        else:
            alias.symlink_to(original)
    except OSError as error:
        pytest.skip("host cannot create this link: " + str(error))
    assert same_path(original, alias)
    assert not same_literal_path(original, alias)
    assert same_literal_path(original, original)
    assert not same_literal_path(str(tmp_path / "child") + "/../original", original)

from tests.support import scenario


def test_literal_command_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_one_literal_invocation', [{'tool': tool, 'command': command, 'expected': expected} for tool, command, expected in [('Bash', 'python "a folder/chef_cli.py" context --runtime codex', ['python', 'a folder/chef_cli.py', 'context', '--runtime', 'codex']), ('PowerShell', '& "C:/Python/python.exe" "a folder/chef_cli.py" context --runtime codex', ['C:/Python/python.exe', 'a folder/chef_cli.py', 'context', '--runtime', 'codex']), ('Bash', "python chef_cli.py query search --path notes.txt --text 'alpha|beta'", ['python', 'chef_cli.py', 'query', 'search', '--path', 'notes.txt', '--text', 'alpha|beta'])]]),
        ('test_shell_syntax_cannot_be_discarded', [{'suffix': suffix} for suffix in [' && echo extra', '; echo extra', ' | cat', ' > result.txt', ' 2>&1', ' < input.txt', ' <<EOF', ' &', '\necho extra', ' $(echo extra)', ' `echo extra`', ' # comment', ' "${HOME}"', " 'unterminated", " 'one'two", ' (echo extra)']]),
        ('test_null_stdin_is_an_explicit_posix_only_option', [{}]),
        ('test_unified_routing_is_separate_from_authorization', [{'arguments': arguments, 'expected': expected} for arguments, expected in [(['mission', 'open', 'garden'], ('lifecycle', ['open', 'garden'])), (['mission', 'resume', 'garden'], ('lifecycle', ['resume', 'garden'])), (['mission', 'close', 'garden'], ('lifecycle', ['close', 'garden'])), (['mission', 'enter', '--mode', 'resume'], ('entry', ['--mode', 'resume'])), (['mission', 'context'], ('state', ['context'])), (['mission', 'set', '--state', 'done'], ('state', ['mission', 'set', '--state', 'done'])), (['unit', 'list'], ('state', ['unit', 'list'])), (['verify', 'Q1'], ('state', ['verify', 'Q1'])), (['worker', 'dispatch'], ('worker', ['dispatch'])), (['health', '--repair'], ('health', ['health', '--repair'])), (['context', '--runtime', 'codex'], ('context', ['--runtime', 'codex'])), (['query', 'read'], ('query', ['read']))]]),
        ('test_unknown_unified_operations_are_not_assigned_another_kind', [{'arguments': arguments} for arguments in [[], ['mission'], ['mission', 'unknown'], ['unknown']]]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('literal_command_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_one_literal_invocation':
                        tool = values['tool']
                        command = values['command']
                        expected = values['expected']
                        assert single_command_tokens(command, tool) == expected
                    if case_id == 'test_shell_syntax_cannot_be_discarded':
                        suffix = values['suffix']
                        with pytest.raises(ValueError, match="unsupported shell syntax"):
                            single_command_tokens("python chef_cli.py verify Q1 --plan plan.json" + suffix, allow_stdin_null=True)
                    if case_id == 'test_null_stdin_is_an_explicit_posix_only_option':
                        command = f'"{sys.executable}" chef_cli.py verify Q1 --plan plan.json < /dev/null'
                        with pytest.raises(ValueError, match="input redirection"):
                            single_command_tokens(command)
                        assert single_control_invocation(command, allow_stdin_null=True) == (
                            "chef_cli.py", ["verify", "Q1", "--plan", "plan.json"])
                        with pytest.raises(ValueError, match="input redirection"):
                            single_command_tokens(command, "PowerShell", allow_stdin_null=True)
                    if case_id == 'test_unified_routing_is_separate_from_authorization':
                        arguments = values['arguments']
                        expected = values['expected']
                        assert classify_unified(arguments) == expected
                    if case_id == 'test_unknown_unified_operations_are_not_assigned_another_kind':
                        arguments = values['arguments']
                        with pytest.raises(ValueError):
                            classify_unified(arguments)


def test_literal_command_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_python_executable_modes_cannot_be_reclassified_as_script_invocations', [{'options': options} for options in ['-cprint123', '-mmodule', '-c code', '-m module', '-Werror', '-X presite=module']]),
        ('test_a_python_basename_is_not_interpreter_identity', [{}]),
        ('test_the_current_interpreter_and_literal_script_options_remain_supported', [{'options': options} for options in ['', '-B', '-B -u', '-X utf8', '-Xutf8=1', '--']]),
        ('test_the_running_process_image_is_a_supported_interpreter', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('literal_command_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_python_executable_modes_cannot_be_reclassified_as_script_invocations':
                        options = values['options']
                        with pytest.raises(ValueError, match="unsupported Python options"):
                            single_control_invocation(f'"{sys.executable}" {options} chef_cli.py context --runtime codex')
                    if case_id == 'test_a_python_basename_is_not_interpreter_identity':
                        fake = tmp_path / "python.exe"
                        fake.write_text("not the running interpreter", encoding="utf-8")
                        with pytest.raises(ValueError, match="current Chef interpreter"):
                            single_control_invocation(f'"{fake}" chef_cli.py context --runtime codex')
                    if case_id == 'test_the_current_interpreter_and_literal_script_options_remain_supported':
                        options = values['options']
                        assert single_control_invocation(f'"{sys.executable}" {options} chef_cli.py context --runtime codex') == (
                            "chef_cli.py", ["context", "--runtime", "codex"])
                    if case_id == 'test_the_running_process_image_is_a_supported_interpreter':
                        from chef.infrastructure.python import running_executable

                        executable = running_executable()
                        assert executable.is_file()
                        assert single_control_invocation(f'"{executable}" -B chef_cli.py context --runtime codex') == (
                            "chef_cli.py", ["context", "--runtime", "codex"])
