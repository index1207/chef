import copy

import json

import ntpath

import os

import posixpath

from pathlib import Path

from types import SimpleNamespace

import pytest

from chef.guards import adapters

from chef.roles import bindings, contracts

from tests.unit.role_setup import declaration

@pytest.mark.skipif(os.name != "nt", reason="requires Windows path equivalence")
def test_windows_same_file_and_controller_normalization_cannot_bypass_exclusions(tmp_path):
    from chef.workers import controller

    target = tmp_path / "packages" / "cache" / "a.py"
    target.parent.mkdir(parents=True)
    target.write_text("content", encoding="utf-8")
    alias = tmp_path / "packages" / "CACHE" / "a.py"
    if not alias.exists():
        pytest.skip("this Windows directory uses case-sensitive names")
    assert target.samefile(alias)
    files = controller.project_paths(str(tmp_path), ["packages/CACHE/a.py"], "files")
    adapter = {"taskContracts": {"package": {"allowedPaths": ["packages/**"], "excludedPaths": ["packages/cache/**"]}}}
    with pytest.raises(ValueError, match="do not fit one declared task"):
        contracts.prepare_request(adapter, {"role": "dev-medium", "files": files})

@pytest.mark.skipif(os.name == "nt", reason="requires distinct POSIX case-sensitive paths")
def test_posix_distinct_case_files_keep_distinct_task_membership(tmp_path):
    lower = tmp_path / "packages" / "cache" / "a.py"
    upper = tmp_path / "packages" / "CACHE" / "a.py"
    lower.parent.mkdir(parents=True)
    lower.write_text("lower", encoding="utf-8")
    if upper.exists():
        pytest.skip("filesystem does not distinguish case")
    upper.parent.mkdir()
    upper.write_text("upper", encoding="utf-8")
    assert not lower.samefile(upper)
    adapter = {"taskContracts": {"package": {"allowedPaths": ["packages/**"], "excludedPaths": ["packages/cache/**"]}}}
    contracts.prepare_request(adapter, {"role": "dev-medium", "files": ["packages/CACHE/a.py"]})
    with pytest.raises(ValueError, match="do not fit one declared task"):
        contracts.prepare_request(adapter, {"role": "dev-medium", "files": ["packages/cache/a.py"]})

from tests.support import scenario


def test_task_scope_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_scope_globs_respect_components', [{'name': name, 'pattern': pattern, 'expected': expected} for name, pattern, expected in [('a.py', '**/*.py', True), ('a/b.py', '*.py', False), ('packages/a/b.py', 'packages/**', True), ('packages/a/b.py', 'packages/*', False)]]),
        ('test_reference_hash_conflict_is_not_overwritten', [{}]),
        ('test_task_native_roles_are_included_before_a_request_is_selected', [{}]),
        ('test_malformed_requirements_fail_before_dispatch', [{'value': value} for value in [{'verifyGrades': None}, {'verifyGrades': ['a', 'a']}, {'model': 'unexpected'}]]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('task_scope_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_scope_globs_respect_components':
                        name = values['name']
                        pattern = values['pattern']
                        expected = values['expected']
                        assert contracts.path_matches(name, pattern) == expected
                    if case_id == 'test_reference_hash_conflict_is_not_overwritten':
                        adapter = declaration(tmp_path)
                        source = next(iter(adapter["taskContracts"]["package"]["readOnlySources"]))
                        adapter["workers"] = {"readOnlySources": {source: "b" * 64}}
                        with pytest.raises(ValueError, match="conflicts"):
                            bindings.request_adapter(adapter, {"taskKind": "package"})
                    if case_id == 'test_task_native_roles_are_included_before_a_request_is_selected':
                        adapter = declaration(tmp_path)
                        config = tmp_path / "package-builder.toml"
                        adapter["slots"] = {"codexAgentConfigs": {"package-builder": {"configFile": str(config), "description": "Package builder"}}}
                        assert bindings.settings(adapter, str(tmp_path))["roleDefinitions"]["codex"]["package-builder"] == str(config)
                        assert any(alias == "package-builder" for alias, _, _ in bindings.native_entries(adapter, str(tmp_path)))
                    if case_id == 'test_malformed_requirements_fail_before_dispatch':
                        value = values['value']
                        path = tmp_path / "adapter.json"
                        path.write_text(json.dumps({"schema": 1, "requirements": value}), encoding="utf-8")
                        with pytest.raises(adapters.GuardOff, match="requirements invalid"):
                            adapters.load_adapter(str(path))
