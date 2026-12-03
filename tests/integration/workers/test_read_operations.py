import hashlib

import json

import os

import sys

from pathlib import Path

from types import SimpleNamespace

import pytest

from chef.workers import backends, read_operations as queries

from tests.integration.workers.read_setup import digest, worker, provider_settings




def test_workspace_symlink_cannot_grant_an_external_tree(worker, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    link = Path(worker["cwd"], "alias.txt")
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlink creation is unavailable")
    with pytest.raises(ValueError, match="outside"):
        queries.execute(worker, queries.parse(["read", "--path", "alias.txt"]))



def test_registered_extension_executes_fixed_argv_and_json_stdin(worker, tmp_path):
    script, settings = provider_settings(tmp_path)
    worker["readOperations"] = queries.bind(settings, worker["cwd"])
    request = queries.parse(["extension", "--provider", "catalog", "--request", '{"operation":"inspect"}'])
    assert queries.execute(worker, request) == {"provider": "catalog", "result": {"observed": "sample"}}
    script.write_text("raise RuntimeError('replaced')", encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        queries.execute(worker, request)





def test_provider_official_extension_host_executes_with_isolated_flags(worker, tmp_path):
    from chef.infrastructure import extension_host

    script, settings = provider_settings(tmp_path)
    command = extension_host.command(script)
    registration = settings["readOnlyQueries"]["catalog"]
    registration["command"] = command
    for authority in (Path(command[3]), Path(extension_host.__file__).resolve()):
        registration["authorityFiles"][str(authority)] = digest(authority)
    worker["readOperations"] = queries.bind(settings, worker["cwd"])
    result = queries.execute(worker, queries.parse(["extension", "--provider", "catalog", "--request", '{"operation":"inspect"}']))
    assert result["result"] == {"observed": "sample"}

def test_extension_descriptor_resolves_and_freezes_current_host_without_mutating_registration(worker, tmp_path):
    from chef.infrastructure import extension_host

    script, settings = provider_settings(tmp_path)
    registration = settings["readOnlyQueries"]["catalog"]
    registration.pop("command")
    registration["extension"] = extension_host.declaration(script)
    registration.pop("authorityFiles")
    before = json.dumps(settings, sort_keys=True)
    worker["readOperations"] = queries.bind(settings, worker["cwd"])
    selected = worker["readOperations"]["queries"]["catalog"]
    assert selected["command"][1:6] == ["-I", "-B", str(extension_host.PLUGIN_ROOT / "extension_host.py"),
                                             "--entrypoint", str(script.resolve())]
    for authority in (script, extension_host.PLUGIN_ROOT / "extension_host.py", Path(extension_host.__file__)):
        assert selected["authorityFiles"][str(authority.resolve())] == digest(authority)
    assert "extension" not in selected and json.dumps(settings, sort_keys=True) == before
    result = queries.execute(worker, queries.parse(["extension", "--provider", "catalog", "--request", '{"operation":"inspect"}']))
    assert result["result"] == {"observed": "sample"}
    script.write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        queries.execute(worker, queries.parse(["extension", "--provider", "catalog", "--request", '{"operation":"inspect"}']))

def test_extension_descriptor_uses_the_executing_chef_host_on_each_binding(worker, tmp_path, monkeypatch):
    from chef.infrastructure import extension_host

    script, _ = provider_settings(tmp_path)
    settings = {"readOnlyQueries": {"catalog": {"extension": extension_host.declaration(script)}}}
    original = queries.bind(settings, worker["cwd"])
    another_core = tmp_path / "another-core"
    another_core.mkdir()
    (another_core / "extension_host.py").write_bytes((extension_host.PLUGIN_ROOT / "extension_host.py").read_bytes())
    monkeypatch.setattr(extension_host, "PLUGIN_ROOT", another_core)
    rebound = queries.bind(settings, worker["cwd"])
    assert original["queries"]["catalog"]["command"][3] != rebound["queries"]["catalog"]["command"][3]
    assert rebound["queries"]["catalog"]["command"][3] == str(another_core / "extension_host.py")
    assert "command" not in settings["readOnlyQueries"]["catalog"]

def test_extension_descriptor_preserves_literal_empty_arguments_in_the_provider_process(worker, tmp_path):
    from chef.infrastructure import extension_host

    script = tmp_path / "arguments.py"
    script.write_text("import json,sys\nrequest=json.load(sys.stdin)\n"
                      "print(json.dumps({'arguments':sys.argv[1:],'request':request['request']}))\n", encoding="utf-8")
    arguments = ["", "literal spaces", ";", "--literal-value"]
    settings = {"readOnlyQueries": {"arguments": {"extension": extension_host.declaration(script, arguments)}}}
    worker["readOperations"] = queries.bind(settings, worker["cwd"])
    assert worker["readOperations"]["queries"]["arguments"]["command"][-len(arguments):] == arguments
    result = queries.execute(worker, queries.parse(["extension", "--provider", "arguments", "--request", '{"operation":"inspect"}']))
    assert result["result"] == {"arguments": arguments, "request": {"operation": "inspect"}}









def test_query_uses_the_frozen_registered_installation_not_the_import_location(worker, tmp_path, monkeypatch):
    selected_script = queries.SCRIPT
    installed_script = tmp_path / "native" / "chef_cli.py"
    installed_script.parent.mkdir()
    installed_script.write_bytes(selected_script.read_bytes())
    monkeypatch.setattr(queries, "SCRIPT", installed_script)
    worker["readOperations"] = queries.bind({}, worker["cwd"])
    monkeypatch.setattr(queries, "SCRIPT", selected_script)
    python = worker["readOperations"]["entrypoint"]["python"]
    command = f'"{python}" -B "{installed_script}" query read --path chapter.txt'
    payload = {"han_worker": worker, "tool_name": "PowerShell", "tool_input": {"command": command}}
    assert queries.invocation_denial(payload) == ""
    assert queries.permitted(str(installed_script), ["query", "read", "--path", "chapter.txt"], worker)
    payload["tool_input"]["command"] = f'"{python}" "{selected_script}" query read --path chapter.txt'
    payload["tool_input"]["expectedScript"] = str(selected_script)
    assert queries.invocation_denial(payload)
    installed_script.write_text("changed", encoding="utf-8")
    payload["tool_input"]["command"] = command
    assert "identity changed" in queries.invocation_denial(payload)



@pytest.mark.parametrize("kind", ["hardlink", "symlink"])
def test_query_rejects_unregistered_script_alias_even_for_the_same_file(worker, tmp_path, monkeypatch, kind):
    registered = tmp_path / "registered" / "chef_cli.py"
    registered.parent.mkdir()
    registered.write_bytes(queries.SCRIPT.read_bytes())
    monkeypatch.setattr(queries, "SCRIPT", registered)
    worker["readOperations"] = queries.bind({}, worker["cwd"])
    alias = tmp_path / "unregistered" / "chef_cli.py"
    alias.parent.mkdir()
    try:
        alias.hardlink_to(registered) if kind == "hardlink" else alias.symlink_to(registered)
    except OSError:
        pytest.skip(kind + " creation is unavailable")
    assert alias.samefile(registered)
    python = worker["readOperations"]["entrypoint"]["python"]
    payload = {"han_worker": worker, "tool_name": "PowerShell",
               "tool_input": {"command": f'"{python}" "{registered}" query read --path chapter.txt'}}
    assert queries.invocation_denial(payload) == ""
    payload["tool_input"]["command"] = f'"{python}" "{alias}" query read --path chapter.txt'
    assert queries.invocation_denial(payload)
    assert not queries.permitted(str(alias), ["query", "read", "--path", "chapter.txt"], worker)

@pytest.mark.parametrize("kind", ["hardlink", "symlink"])
def test_query_rejects_unregistered_interpreter_alias_with_identical_image(worker, tmp_path, kind):
    registered = tmp_path / "registered" / "python.exe"
    registered.parent.mkdir()
    registered.write_bytes(Path(worker["readOperations"]["entrypoint"]["python"]).read_bytes())
    binding = worker["readOperations"]["entrypoint"]
    binding.update(python=str(registered), pythonSha256=digest(registered))
    binding.pop("pythonAlias", None)
    alias = tmp_path / "unregistered" / "python.exe"
    alias.parent.mkdir()
    try:
        alias.hardlink_to(registered) if kind == "hardlink" else alias.symlink_to(registered)
    except OSError:
        pytest.skip(kind + " creation is unavailable")
    assert alias.samefile(registered)
    script = binding["path"]
    payload = {"han_worker": worker, "tool_name": "PowerShell",
               "tool_input": {"command": f'"{registered}" "{script}" query read --path chapter.txt'}}
    assert queries.invocation_denial(payload) == ""
    payload["tool_input"]["command"] = f'"{alias}" "{script}" query read --path chapter.txt'
    assert queries.invocation_denial(payload)


def test_current_windows_app_alias_is_explicitly_bound_and_revalidated(worker):
    alias = worker["readOperations"]["entrypoint"].get("pythonAlias")
    if alias is None:
        pytest.skip("current interpreter does not use a Windows app alias")
    assert alias["path"] == str(Path(sys.executable).absolute())
    payload = {"han_worker": worker, "tool_name": "PowerShell",
               "tool_input": {"command": f'"{alias["path"]}" "{queries.SCRIPT}" query read --path chapter.txt'}}
    assert queries.invocation_denial(payload) == ""
    alias["identity"]["size"] += 1
    assert "app alias identity changed" in queries.invocation_denial(payload)

from tests.support import scenario
from tests.integration.workers.read_setup import make_worker
