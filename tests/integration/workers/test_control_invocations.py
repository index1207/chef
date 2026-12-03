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
