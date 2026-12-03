"""The official extension host pins Chef before loading a registered adapter."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from chef.infrastructure import extension_host






def test_declaration_executes_the_current_official_host(tmp_path, monkeypatch):
    for name in ("previous-core", "current-core"):
        package = tmp_path / name
        for relative in ("extension_host.py", "chef/__init__.py", "chef/cli/__init__.py", "chef/cli/entrypoints.py",
                         "chef/infrastructure/__init__.py", "chef/infrastructure/extension_host.py"):
            target = package / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(extension_host.PLUGIN_ROOT / relative, target)
    script = tmp_path / "adapter.py"
    script.write_text("import chef,json,sys\nprint(json.dumps({'chef':chef.__file__,'args':sys.argv[1:]}))\n",
                      encoding="utf-8")
    monkeypatch.setattr(extension_host, "PLUGIN_ROOT", tmp_path / "previous-core")
    registration = json.loads(json.dumps({"extension": extension_host.declaration(
        script, ["&", "$UNCHANGED", "$(literal)", "", "UTF-8 한글"])}))
    monkeypatch.setattr(extension_host, "PLUGIN_ROOT", tmp_path / "current-core")
    result = subprocess.run(extension_host.resolve(registration), capture_output=True, text=True,
                            encoding="utf-8", timeout=10)
    assert result.returncode == 0, result.stderr
    value = json.loads(result.stdout)
    assert Path(value["chef"]).samefile(tmp_path / "current-core/chef/__init__.py")
    assert value["args"] == ["&", "$UNCHANGED", "$(literal)", "", "UTF-8 한글"]








def test_host_keeps_selected_chef_stdio_cwd_and_sibling_imports(tmp_path):
    extension, hostile, cwd = tmp_path / "extension", tmp_path / "hostile", tmp_path / "cwd"
    for directory in (extension, hostile, cwd):
        directory.mkdir()
        (directory / "chef").mkdir()
        (directory / "chef/__init__.py").write_text("raise RuntimeError('shadow Chef executed')\n", encoding="utf-8")
    marker = tmp_path / "shadow-startup"
    (hostile / "sitecustomize.py").write_text(
        "from pathlib import Path\nPath(" + repr(str(marker)) + ").write_text('executed')\n", encoding="utf-8")
    (extension / "local_helper.py").write_text("VALUE = 'sibling'\n", encoding="utf-8")
    script = extension / "adapter.py"
    script.write_text("import chef,json,os,sys\nfrom local_helper import VALUE\n"
                      "print(json.dumps({'chef':chef.__file__,'cwd':os.getcwd(),'args':sys.argv[1:],"
                      "'input':sys.stdin.read(),'helper':VALUE}))\n"
                      "print('extension stderr', file=sys.stderr)\n", encoding="utf-8")
    result = subprocess.run(extension_host.command(script, ["--option", "literal space"]), cwd=cwd,
                            env={**os.environ, "PYTHONPATH": str(hostile)}, input="UTF-8 한글", text=True,
                            encoding="utf-8", capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    value = json.loads(result.stdout)
    assert Path(value["chef"]).samefile(extension_host.PLUGIN_ROOT / "chef/__init__.py")
    assert Path(value["cwd"]).samefile(cwd)
    assert value["args"] == ["--option", "literal space"]
    assert value["input"] == "UTF-8 한글" and value["helper"] == "sibling"
    assert result.stderr.strip() == "extension stderr"
    assert not marker.exists()


def test_extension_exit_status_propagates_and_nonisolated_launch_is_rejected(tmp_path):
    script = tmp_path / "adapter.py"
    script.write_text("raise SystemExit(17)\n", encoding="utf-8")
    assert subprocess.run(extension_host.command(script), capture_output=True, timeout=10).returncode == 17
    argv = extension_host.command(script)
    argv.remove("-I")
    result = subprocess.run(argv, capture_output=True, timeout=10)
    assert result.returncode == 2 and b"Python -I" in result.stderr


@pytest.mark.parametrize("omit_bytecode_flag", [False, True])
def test_extension_host_keeps_a_clean_package_free_of_bytecode(tmp_path, monkeypatch, omit_bytecode_flag):
    package = tmp_path / "package"
    for relative in ("extension_host.py", "chef/__init__.py", "chef/cli/__init__.py", "chef/cli/entrypoints.py",
                     "chef/infrastructure/__init__.py", "chef/infrastructure/extension_host.py"):
        target = package / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(extension_host.PLUGIN_ROOT / relative, target)
    script = tmp_path / "adapter.py"
    script.write_text("import sys\nassert sys.dont_write_bytecode\n", encoding="utf-8")
    monkeypatch.setattr(extension_host, "PLUGIN_ROOT", package)
    argv = extension_host.command(script)
    if omit_bytecode_flag:
        argv.remove("-B")
    result = subprocess.run(argv, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert list(package.rglob("__pycache__")) == []

from tests.support import scenario


def test_extension_declaration_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_command_is_explicit_and_does_not_need_pythonpath', [{}]),
        ('test_declaration_resolves_with_current_chef_without_pinning_host', [{}]),
        ('test_declaration_rejects_unstructured_execution_data', [{'field': field, 'invalid': invalid} for field, invalid in [('unknown', 'value'), ('env', {}), ('shell', False), ('arguments', '--one value'), ('arguments', None), ('arguments', [1]), ('arguments', ['bad\x00argument']), ('entrypoint', 'relative.py'), ('entrypoint', '$ADAPTER_HOME/adapter.py'), ('entrypoint', None), ('entrypoint', 'bad\x00path'), ('python', 'python'), ('python', None), ('python', 'bad\x00path')]]),
        ('test_declaration_rejects_ambiguous_legacy_or_shell_fields', [{'field': field, 'value': value} for field, value in [('command', None), ('run', 'old command'), ('env', {}), ('environment', {}), ('shell', True)]]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('extension_declaration_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_command_is_explicit_and_does_not_need_pythonpath':
                        script = tmp_path / "extension.py"
                        script.write_text("pass\n", encoding="utf-8")
                        argv = extension_host.command(script, ["--value", "literal space"])
                        assert argv == [sys.executable, "-I", "-B", str(extension_host.PLUGIN_ROOT / "extension_host.py"),
                                        "--entrypoint", str(script.resolve()), "--", "--value", "literal space"]
                        with pytest.raises(ValueError, match="absolute"):
                            extension_host.command("relative.py")
                    if case_id == 'test_declaration_resolves_with_current_chef_without_pinning_host':
                        script = tmp_path / "adapter.py"
                        script.write_text("pass\n", encoding="utf-8")
                        previous = tmp_path / "previous-core"
                        current = tmp_path / "current-core"
                        monkeypatch.setattr(extension_host, "PLUGIN_ROOT", previous)
                        value = extension_host.declaration(script, ["--slot", "{name}", "literal & value"], python=sys.executable)
                        registered = json.loads(json.dumps({"extension": value, "id": "adapter"}))
                        assert str(previous) not in json.dumps(registered)
                        assert "command" not in registered and "run" not in registered
                        monkeypatch.setattr(extension_host, "PLUGIN_ROOT", current)
                        # Consumers resolve their existing placeholders before choosing the host.
                        registered["extension"]["arguments"][1] = "workspace-a"
                        argv = extension_host.resolve(registered)
                        assert argv == [sys.executable, "-I", "-B", str(current / "extension_host.py"),
                                        "--entrypoint", str(script.resolve()), "--", "--slot", "workspace-a", "literal & value"]
                        assert extension_host.resolve(registered, legacy_key="run") == argv
                    if case_id == 'test_declaration_rejects_unstructured_execution_data':
                        field = values['field']
                        invalid = values['invalid']
                        script = tmp_path / "adapter.py"
                        script.write_text("pass\n", encoding="utf-8")
                        value = {"entrypoint": str(script), "arguments": []}
                        value[field] = invalid
                        with pytest.raises(ValueError):
                            extension_host.resolve({"extension": value})
                    if case_id == 'test_declaration_rejects_ambiguous_legacy_or_shell_fields':
                        field = values['field']
                        value = values['value']
                        script = tmp_path / "adapter.py"
                        script.write_text("pass\n", encoding="utf-8")
                        spec = {"extension": extension_host.declaration(script), field: value}
                        with pytest.raises(ValueError, match="cannot be combined"):
                            extension_host.resolve(spec)


def test_extension_declaration_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_declaration_validation_and_legacy_resolution_keep_existing_contracts', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('extension_declaration_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_declaration_validation_and_legacy_resolution_keep_existing_contracts':
                        script = tmp_path / "adapter.py"
                        script.write_text("pass\n", encoding="utf-8")
                        assert extension_host.validate_declaration({"entrypoint": str(script)}) == {
                            "entrypoint": str(script.resolve()), "arguments": []}
                        assert extension_host.declaration(script, ("literal", ""))["arguments"] == ["literal", ""]
                        for invalid in (None, [], "--shell", {"arguments": []}):
                            with pytest.raises(ValueError):
                                extension_host.validate_declaration(invalid)
                        with pytest.raises(ValueError):
                            extension_host.declaration(script, "--not-an-argv-array")
                        with pytest.raises(ValueError):
                            extension_host.declaration(script, [1])
                        with pytest.raises(ValueError):
                            extension_host.resolve([], legacy_key="command")
                        with pytest.raises(ValueError):
                            extension_host.resolve({}, legacy_key="argv")
                        original = ["legacy-program", "literal & data", 1]
                        assert extension_host.resolve({"command": original}) is original
                        raw = "legacy command && existing runner behavior"
                        assert extension_host.resolve({"run": raw}, legacy_key="run") is raw
                        assert extension_host.resolve({"id": "legacy-without-command"}) is None
                        assert extension_host.command(script, [1])[-1] == "1"
