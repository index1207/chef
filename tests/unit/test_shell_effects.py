import pytest

from chef.guards import commands, effects


@pytest.mark.parametrize('command,tool', [
    ('builder test --target latest | Select-String "ready|done"', 'PowerShell'),
    ('runner test ./artifact --flag 2>&1 | head -n 2', 'Bash'),
])
def test_cli_arguments_are_not_writes(command, tool, tmp_path):
    result = effects.analyze_shell(command, tool, tmp_path)
    assert len(result.scopes) == 2
    assert not result.writes
    assert 'test' not in result.explicit_paths


@pytest.mark.parametrize('command', [
    'runner test > Protected/out.txt',
    'runner test | Set-Content Protected/out.txt',
])
def test_explicit_output_is_a_write(command, tmp_path):
    result = effects.analyze_shell(command, 'PowerShell', tmp_path)
    assert str(tmp_path / 'Protected/out.txt') in result.writes


@pytest.mark.parametrize('command', [
    'runner test || publish', 'runner test && publish', 'runner test | $stage',
    'runner test | Select-String $(change)', 'runner test | Select-String ready; publish',
])
def test_nonliteral_input_is_not_a_literal_pipeline(command, tmp_path):
    assert effects.analyze_shell(command, 'PowerShell', tmp_path).scopes is None


@pytest.mark.parametrize('args,kind', [
    (['grep', '-e', 'resolve'], 'read'),
    (['resolve', '-n', '-c123', 'sample'], 'preview'),
    (['resolve', '-n', '-af'], 'write'),
    (['resolve', '-am', '-c', '123'], 'write'),
    (['print', '-oresult.txt'], 'write'),
    (['client', '-i'], 'write'),
    (['future-operation'], 'unknown'),
])
def test_perforce_effect_does_not_confer_authority(args, kind):
    assert commands.classify_p4(args[0], args[1:]) == kind
