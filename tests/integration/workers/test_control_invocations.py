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


def test_codex_verifier_sandbox_grants_only_its_validated_project_cache(worker, tmp_path, monkeypatch):
    import copy
    from pathlib import Path
    from chef.verification import execution
    from chef.workers import backends

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    with execution.workspace_scope(worker["cwd"]):
        expected = execution.registry_directory()
    other = tmp_path / "other-project"
    other.mkdir()
    with execution.workspace_scope(other):
        other_cache = execution.registry_directory()
        # A parent context must not silently choose another project's cache.
        assert verification.writable_directories(worker, worker["cwd"]) == [str(expected)]
    assert expected.is_dir() and not other_cache.exists()
    config = {"model": "inherit", "effort": "inherit", "instructions": "fixture", "session": "fixture"}
    args = ("codex", "fixture-cli", "verifier", config, worker["cwd"], tmp_path, {})
    argv = backends.command(*args, worker_data=worker)
    assert argv[argv.index("--sandbox") + 1] == "workspace-write"
    assert [argv[index + 1] for index, value in enumerate(argv) if value == "--add-dir"] == [str(expected)]
    for role in ("researcher", "dev-medium"):
        argv = backends.command("codex", "fixture-cli", role, config, worker["cwd"], tmp_path, {},
                                worker_data=worker)
        assert "--add-dir" not in argv
    supervised = {**worker, "owner": {**worker["owner"], "supervisedVerification": True}}
    assert "--add-dir" not in backends.command(*args, worker_data=supervised)
    with pytest.raises(ValueError, match="sandbox project differs"):
        verification.writable_directories(worker, str(other))
    with pytest.raises(ValueError, match="sandbox project differs"):
        backends.command("codex", "fixture-cli", "verifier", config, str(other), tmp_path, {}, worker_data=worker)
    for field in ("verification", "readOperations"):
        invalid = copy.deepcopy(worker)
        if field == "verification":
            invalid["owner"][field]["sha256"] = "0" * 64
        else:
            invalid[field]["entrypoint"]["sha256"] = "0" * 64
        with pytest.raises(ValueError):
            backends.command(*args, worker_data=invalid)
    missing = copy.deepcopy(worker)
    del missing["owner"]["verification"]
    assert "--add-dir" not in backends.command(*args, worker_data=missing)
    with pytest.raises(ValueError):
        verification.writable_directories(missing, worker["cwd"])


def test_cross_cache_verifier_uses_the_validated_issuer_authority(worker, tmp_path, monkeypatch):
    import copy
    import importlib.util
    import shutil

    modules, scripts = [], []
    for name in ("owner-cache", "guard-cache"):
        cache = tmp_path / name
        cache.mkdir()
        script = cache / "chef_cli.py"
        source = cache / "verification.py"
        shutil.copyfile(verification.UNIFIED, script)
        shutil.copyfile(verification.__file__, source)
        spec = importlib.util.spec_from_file_location(name.replace("-", "_"), source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.UNIFIED = script
        modules.append(module)
        scripts.append(script)
    producer, consumer = modules
    assert producer.UNIFIED != consumer.UNIFIED != verification.UNIFIED
    monkeypatch.setattr(read_operations, "SCRIPT", scripts[0])
    worker["readOperations"] = read_operations.bind({}, worker["cwd"])
    authority = read_operations.entrypoint(worker)
    argv = producer.invocation(worker)
    assert argv[:2] == [authority["python"], str(scripts[0])]
    assert consumer.invocation(worker) == argv
    assert consumer.permitted(argv[1], argv[2:], worker)
    monkeypatch.setattr(verification, "UNIFIED", scripts[1])
    text = " ".join('"' + value + '"' for value in argv)
    assert context.denial(payload(worker, text)) == ""
    assert not consumer.permitted(str(scripts[1]), argv[2:], worker)
    alias = tmp_path / "unregistered/chef_cli.py"
    alias.parent.mkdir()
    os.link(scripts[0], alias)
    assert not consumer.permitted(str(alias), argv[2:], worker)
    for field in ("sha256", "pythonSha256"):
        changed = copy.deepcopy(worker)
        changed["readOperations"]["entrypoint"][field] = "0" * 64
        assert not consumer.permitted(argv[1], argv[2:], changed)
        with pytest.raises(ValueError, match="identity changed"):
            producer.invocation(changed)
    missing = copy.deepcopy(worker)
    del missing["readOperations"]["entrypoint"]
    assert not consumer.permitted(argv[1], argv[2:], missing)
    with pytest.raises(ValueError, match="registered Python image"):
        producer.invocation(worker, python=str(tmp_path / "different-python"))
    scripts[0].write_text("# changed issuer implementation", encoding="utf-8")
    assert not consumer.permitted(argv[1], argv[2:], worker)
    with pytest.raises(ValueError, match="identity changed"):
        producer.invocation(worker)




@pytest.mark.parametrize("unified", [False, True])
@pytest.mark.parametrize("runtime", ["claude", "codex", "grok", "hermes"])
def test_project_alias_cannot_select_a_different_lexical_adapter(worker, tmp_path, runtime, unified):
    from chef.guards.adapters import adapter_relatives
    from chef.infrastructure import configuration
    from chef.infrastructure.paths import same_path

    worker["owner"]["runtime"] = runtime
    registered = tmp_path / "registry/adapter.json"
    registered.parent.mkdir()
    registered.write_text("{}", encoding="utf-8")
    binding = tmp_path / ".chef/binding.json"
    binding.parent.mkdir()
    binding.write_text(json.dumps({"schema": 1, "registry": str(registered.parent),
                                   "adapterPath": str(registered)}), encoding="utf-8")
    other = tmp_path.parent / (tmp_path.name + "-other")
    other.mkdir()
    other_adapter = other.joinpath(*adapter_relatives(runtime)[0])
    other_adapter.parent.mkdir(parents=True)
    other_adapter.write_text("{}", encoding="utf-8")
    alias = other / "alias"
    try:
        alias.symlink_to(tmp_path, target_is_directory=True)
    except OSError as error:
        if os.name != "nt":
            pytest.skip("host cannot create a directory alias: " + str(error))
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "New-Item -ItemType Junction -Path $env:CHEF_TEST_ALIAS -Target $env:CHEF_TEST_TARGET -ErrorAction Stop | Out-Null"],
            env={**os.environ, "CHEF_TEST_ALIAS": str(alias), "CHEF_TEST_TARGET": str(tmp_path)},
            capture_output=True, text=True, timeout=15,
        )
        assert result.returncode == 0, result.stderr
    assert same_path(alias, tmp_path)
    original = configuration.locate(worker["cwd"], runtime)
    selected = configuration.locate(str(alias), runtime)
    assert original.project == str(tmp_path)
    assert original.adapter_path == str(registered)
    assert selected.project == str(other)
    assert selected.adapter_path == str(other_adapter)

    selectors = owner_arguments(worker)
    script = verification.UNIFIED if unified else verification.LEGACY
    arguments = read_arguments(["context"], selectors, unified)
    assert verification.control_read(str(script), arguments, worker)
    selectors[1] = str(alias)
    arguments = read_arguments(["context"], selectors, unified)
    assert not verification.control_read(str(script), arguments, worker)
    text = f'"{sys.executable}" "{script}" ' + " ".join('"' + value + '"' for value in arguments)
    assert "project differs" in context.denial(payload(worker, text))
    operation = ["verify", "Q1", "--plan", worker["owner"]["verification"]["path"]]
    arguments = operation + selectors if unified else selectors + operation
    assert not verification.permitted(str(script), arguments, worker)

from tests.support import scenario
from tests.integration.workers.control_setup import make_worker
