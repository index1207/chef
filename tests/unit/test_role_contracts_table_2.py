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
from tests.support import scenario




def test_task_contract_6(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_exclusions_also_apply_to_trusted_read_only_unit_scope', [{}]),
        ('test_empty_exclusions_keep_allowed_paths_available', [{}]),
        ('test_invalid_excluded_path_patterns_fail_before_selection', [{'value': value} for value in [None, 'packages/cache/**', [None], [''], ['../cache/**'], ['/cache/**'], ['C:/cache/**'], ['packages//cache/**'], ['packages/./cache/**']]]),
        ('test_exclusions_use_the_same_execution_platform_separators', [{'path_module': path_module, 'accepted': accepted} for path_module, accepted in [(posixpath, True), (ntpath, False)]]),
        ('test_allowed_and_excluded_patterns_share_platform_case_rules', [{'path_module': path_module, 'allowed_case_variant': allowed_case_variant, 'excluded_case_variant': excluded_case_variant} for path_module, allowed_case_variant, excluded_case_variant in [(ntpath, True, False), (posixpath, False, True)]]),
        ('test_windows_case_variant_cannot_bypass_exclusions', [{'mode': mode} for mode in ['automatic', 'explicit', 'trusted-read', 'actual-role']]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('task_contract_6', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_exclusions_also_apply_to_trusted_read_only_unit_scope':
                        adapter = declaration(tmp_path)
                        adapter["taskContracts"]["package"]["excludedPaths"] = ["packages/cache/**"]
                        request = {"role": "code-reviewer", "taskKind": "package", "files": []}
                        with pytest.raises(ValueError, match="outside the selected task"):
                            contracts.prepare_request(adapter, request, scope=["packages/cache/a.py"])
                    if case_id == 'test_empty_exclusions_keep_allowed_paths_available':
                        adapter = declaration(tmp_path)
                        adapter["taskContracts"]["package"]["excludedPaths"] = []
                        request = {"role": "dev-medium", "files": ["packages/a.py"]}
                        contracts.prepare_request(adapter, request)
                        assert request["taskKind"] == "package"
                    if case_id == 'test_invalid_excluded_path_patterns_fail_before_selection':
                        value = values['value']
                        adapter = declaration(tmp_path)
                        adapter["taskContracts"]["package"]["excludedPaths"] = value
                        with pytest.raises(ValueError, match="excludedPaths"):
                            contracts.prepare_request(adapter, {"role": "dev-medium", "files": ["packages/a.py"]})
                    if case_id == 'test_exclusions_use_the_same_execution_platform_separators':
                        path_module = values['path_module']
                        accepted = values['accepted']
                        monkeypatch.setattr(contracts, "os", SimpleNamespace(path=path_module))
                        adapter = {"taskContracts": {"package": {"allowedPaths": ["packages/**"], "excludedPaths": ["packages/cache/**"]}}}
                        request = {"role": "dev-medium", "taskKind": "package", "files": [r"packages/cache\a.py"]}
                        if accepted:
                            contracts.prepare_request(adapter, request)
                        else:
                            with pytest.raises(ValueError, match="outside the selected task"):
                                contracts.prepare_request(adapter, request)
                    if case_id == 'test_allowed_and_excluded_patterns_share_platform_case_rules':
                        path_module = values['path_module']
                        allowed_case_variant = values['allowed_case_variant']
                        excluded_case_variant = values['excluded_case_variant']
                        monkeypatch.setattr(contracts, "os", SimpleNamespace(path=path_module))
                        contract = {"allowedPaths": ["packages/**"], "excludedPaths": ["packages/cache/**"]}
                        assert contracts.contains_path(contract, "PACKAGES/source.py") is allowed_case_variant
                        assert contracts.contains_path(contract, "packages/CACHE/a.py") is excluded_case_variant
                    if case_id == 'test_windows_case_variant_cannot_bypass_exclusions':
                        mode = values['mode']
                        monkeypatch.setattr(contracts, "os", SimpleNamespace(path=ntpath))
                        adapter = {"taskContracts": {"package": {
                            "allowedPaths": ["packages/**"], "excludedPaths": ["packages/cache/**"],
                            "roles": {"implement": "package-builder"},
                        }}}
                        request = {"role": "dev-medium", "files": ["packages/CACHE/a.py"]}
                        options = {}
                        if mode in ("explicit", "actual-role"):
                            request["taskKind"] = "package"
                        if mode == "actual-role":
                            request["actualRole"] = "package-builder"
                        if mode == "trusted-read":
                            request.update(role="code-reviewer", files=[])
                            options["scope"] = ["packages/CACHE/a.py"]
                        with pytest.raises(ValueError, match="outside the selected task|do not fit one declared task"):
                            contracts.prepare_request(adapter, request, **options)
