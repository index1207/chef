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




def test_task_contract_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_loader_keeps_required_membership_after_local_and_platform_replacement', [{'runtime': runtime} for runtime in ['claude', 'codex', 'grok', 'hermes']]),
        ('test_only_selected_runtime_and_platform_requirements_apply', [{}]),
        ('test_requirements_survive_raw_runtime_layers_before_os_merging', [{'runtime': runtime} for runtime in ['claude', 'codex', 'grok', 'hermes']]),
        ('test_task_grades_are_available_without_replacing_verification_settings', [{}]),
        ('test_existing_grade_strings_keep_the_original_membership_contract', [{}]),
        ('test_required_grade_can_be_used_by_the_real_plan_template', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('task_contract_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_loader_keeps_required_membership_after_local_and_platform_replacement':
                        runtime = values['runtime']
                        monkeypatch.setattr(adapters, "platform_name", lambda: "linux")
                        base = {
                            "schema": 1,
                            "requirements": {"verifyGrades": ["base-pass"], "workerCapabilities": ["read.file"]},
                            "verify": {"backend": "cli", "grades": ["optional"], "resources": ["resource-a"]},
                            "platforms": {"linux": {"requirements": {"verifyGrades": ["platform-pass"]}}},
                            "runtimes": {runtime: {"requirements": {"verifyGrades": ["runtime-pass"]}}},
                        }
                        local = {"requirements": {"verifyGrades": []}, "verify": {"grades": ["local-only"], "readiness": {"ready": True}}}
                        path = tmp_path / "adapter.json"
                        path.write_text(json.dumps(base), encoding="utf-8")
                        (tmp_path / "local.json").write_text(json.dumps(local), encoding="utf-8")
                        loaded = adapters.load_adapter(str(path), runtime=runtime)
                        assert loaded["verify"] == {
                            "backend": "cli", "grades": ["local-only", "base-pass", "platform-pass", "runtime-pass"],
                            "resources": ["resource-a"], "readiness": {"ready": True},
                        }
                        assert loaded["requirements"]["workerCapabilities"] == ["read.file"]
                        assert json.loads(path.read_text(encoding="utf-8")) == base
                    if case_id == 'test_only_selected_runtime_and_platform_requirements_apply':
                        monkeypatch.setattr(adapters, "platform_name", lambda: "windows")
                        source = {"schema": 1, "platforms": {"linux": {"requirements": {"verifyGrades": ["linux-only"]}}},
                                  "runtimes": {"grok": {"requirements": {"verifyGrades": ["grok-only"]}}}}
                        path = tmp_path / "adapter.json"
                        path.write_text(json.dumps(source), encoding="utf-8")
                        assert adapters.load_adapter(str(path), runtime="codex") == source
                    if case_id == 'test_requirements_survive_raw_runtime_layers_before_os_merging':
                        runtime = values['runtime']
                        monkeypatch.setattr(adapters, "platform_name", lambda: "linux")

                        def requirement(name):
                            return {"verifyGrades": [name + "-pass"], "workerCapabilities": ["read." + name]}

                        def source(prefix):
                            return {
                                "requirements": requirement(prefix + "-base"),
                                "runtimes": {runtime: {
                                    "requirements": requirement(prefix + "-runtime"),
                                    "platforms": {"linux": {"requirements": requirement(prefix + "-runtime-os")}},
                                }},
                                "platforms": {"linux": {
                                    "requirements": requirement(prefix + "-os"),
                                    "runtimes": {runtime: {
                                        "requirements": requirement(prefix + "-os-runtime"),
                                        "platforms": {"linux": {"requirements": requirement(prefix + "-os-runtime-os")}},
                                    }},
                                }},
                            }

                        adapter = {"schema": 1, "verify": {"grades": ["optional"]}, **source("adapter")}
                        path = tmp_path / "adapter.json"
                        path.write_text(json.dumps(adapter), encoding="utf-8")
                        (tmp_path / "local.json").write_text(json.dumps(source("local")), encoding="utf-8")
                        loaded = adapters.load_adapter(str(path), runtime=runtime)
                        layers = [prefix + "-" + layer for prefix in ("adapter", "local")
                                  for layer in ("base", "runtime", "runtime-os", "os", "os-runtime", "os-runtime-os")]
                        assert set(loaded["requirements"]["verifyGrades"]) == {name + "-pass" for name in layers}
                        assert set(loaded["requirements"]["workerCapabilities"]) == {"read." + name for name in layers}
                        assert set(loaded["verify"]["grades"]) == {"optional", *(name + "-pass" for name in layers)}
                    if case_id == 'test_task_grades_are_available_without_replacing_verification_settings':
                        adapter = declaration(tmp_path)
                        adapter["verify"] = {"backend": "cli", "grades": ["optional"], "resources": {"build": 1}}
                        result = contracts.apply_requirements(adapter)
                        assert result["verify"] == {"backend": "cli", "grades": ["optional", "package-pass", "guide-pass"],
                                                    "resources": {"build": 1}}
                        assert adapter["verify"]["grades"] == ["optional"]
                    if case_id == 'test_existing_grade_strings_keep_the_original_membership_contract':
                        from chef.mission import managed_plans

                        original = ["manual review", "수동 확인", "manual review"]
                        adapter = {"schema": 1, "verify": {"grades": original},
                                   "requirements": {"verifyGrades": ["package-pass"]}}
                        path = tmp_path / "adapter.json"
                        path.write_text(json.dumps(adapter), encoding="utf-8")
                        loaded = adapters.load_adapter(str(path))
                        assert loaded["verify"]["grades"] == [*original, "package-pass"]
                        for grade in original:
                            assert managed_plans.template(str(tmp_path), {"files": "-"}, loaded["verify"]["grades"], grade)["grade"] == grade
                    if case_id == 'test_required_grade_can_be_used_by_the_real_plan_template':
                        from chef.mission import managed_plans

                        adapter = contracts.apply_requirements({"schema": 1, "verify": {"grades": ["optional"]},
                                                               "requirements": {"verifyGrades": ["package-pass"]}})
                        plan = managed_plans.template(str(tmp_path), {"files": "-"}, adapter["verify"]["grades"], "package-pass")
                        assert plan["grade"] == "package-pass"


def test_task_contract_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_automatic_task_selection_binds_roles_references_and_capabilities', [{}]),
        ('test_controller_worker_settings_preserves_the_selected_task_references', [{}]),
        ('test_read_only_role_selects_task_from_trusted_unit_scope_without_write_grant', [{}]),
        ('test_request_cannot_supply_its_own_trusted_unit_scope', [{}]),
        ('test_explicit_task_cannot_misclassify_the_trusted_unit_scope', [{}]),
        ('test_request_cannot_replace_the_trusted_unit_task_domain', [{'overrides': overrides} for overrides in [{'files': ['guides/a.md']}, {'files': ['guides/a.md'], 'taskKind': 'guide'}, {'files': ['packages/a.py'], 'taskKind': 'guide'}, {'files': ['packages/a.py'], 'actualRole': 'guide-builder'}]]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('task_contract_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_automatic_task_selection_binds_roles_references_and_capabilities':
                        adapter = declaration(tmp_path)
                        original = copy.deepcopy(adapter)
                        request = {"role": "dev-medium", "files": ["packages/a/source.py"], "requiredTools": ["Edit"],
                                   "taskContract": {"roles": {"implement": "untrusted-builder"}}}
                        contracts.prepare_request(adapter, request)
                        assert request["taskKind"] == "package"
                        assert request["requiredTools"] == ["Edit", "Read"]
                        assert request["requiredCapabilities"] == ["read.file"]
                        assert contracts.task_roles(adapter, request)["implement"] == "package-builder"
                        selected = bindings.request_adapter(adapter, request)
                        assert selected["roles"]["review"] == "package-reviewer"
                        assert selected["workers"]["readOnlySources"] == adapter["taskContracts"]["package"]["readOnlySources"]
                        assert adapter == original
                    if case_id == 'test_controller_worker_settings_preserves_the_selected_task_references':
                        from chef.workers import controller

                        adapter = declaration(tmp_path)
                        request = {"project": str(tmp_path), "role": "dev-medium", "taskKind": "package",
                                   "actualRole": "package-builder", "allowedRuntimes": ["codex"]}
                        settings = controller.worker_settings(adapter, request)
                        assert settings["projectRoles"]["implement"] == "package-builder"
                        assert settings["readOnlySources"] == adapter["taskContracts"]["package"]["readOnlySources"]
                    if case_id == 'test_read_only_role_selects_task_from_trusted_unit_scope_without_write_grant':
                        request = {"role": "code-reviewer", "files": [], "inputPaths": ["reference.md"]}
                        contracts.prepare_request(declaration(tmp_path), request, scope=["packages/a.py"])
                        assert request["taskKind"] == "package"
                        assert request["files"] == []
                        assert request["inputPaths"] == ["reference.md"]
                        assert contracts.task_roles(declaration(tmp_path), request)["review"] == "package-reviewer"
                    if case_id == 'test_request_cannot_supply_its_own_trusted_unit_scope':
                        request = {"role": "code-reviewer", "files": [], "taskScopeFiles": ["packages/a.py"]}
                        contracts.prepare_request(declaration(tmp_path), request)
                        assert "taskKind" not in request
                    if case_id == 'test_explicit_task_cannot_misclassify_the_trusted_unit_scope':
                        with pytest.raises(ValueError, match="outside the selected task"):
                            contracts.prepare_request(declaration(tmp_path), {"role": "code-reviewer", "files": [], "taskKind": "guide"},
                                                      scope=["packages/a.py"])
                    if case_id == 'test_request_cannot_replace_the_trusted_unit_task_domain':
                        overrides = values['overrides']
                        request = {"role": "dev-medium", **overrides}
                        with pytest.raises(ValueError, match="outside the selected task|actualRole cannot override"):
                            contracts.prepare_request(declaration(tmp_path), request, scope=["packages/a.py"])


def test_task_contract_3(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_same_domain_keeps_subset_and_explicit_file_contracts', [{'files': files, 'scope': scope} for files, scope in [(['packages/a.py'], ['packages/a.py', 'packages/b.py']), (['packages/explicit.py'], ['packages/unit.py'])]]),
        ('test_adapter_without_task_contracts_keeps_explicit_scope_compatibility', [{}]),
        ('test_legacy_unresolved_unit_keeps_explicit_scope_compatibility', [{'scope': scope} for scope in [None, []]]),
        ('test_read_only_roles_keep_trusted_unit_domain_selection', [{'role': role} for role in ['researcher', 'code-reviewer', 'reviewer-small']]),
        ('test_explicit_kind_still_disambiguates_the_trusted_unit_scope', [{}]),
        ('test_global_capability_requirements_also_apply_without_task_kind', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('task_contract_3', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_same_domain_keeps_subset_and_explicit_file_contracts':
                        files = values['files']
                        scope = values['scope']
                        request = {"role": "dev-medium", "files": files}
                        contracts.prepare_request(declaration(tmp_path), request, scope=scope)
                        assert request["taskKind"] == "package"
                        assert request["files"] == files
                    if case_id == 'test_adapter_without_task_contracts_keeps_explicit_scope_compatibility':
                        request = {"role": "dev-medium", "files": ["guides/explicit.md"]}
                        contracts.prepare_request({"roles": {"implement": "default-builder"}}, request, scope=["packages/unit.py"])
                        assert "taskKind" not in request
                        assert request["files"] == ["guides/explicit.md"]
                    if case_id == 'test_legacy_unresolved_unit_keeps_explicit_scope_compatibility':
                        scope = values['scope']
                        request = {"role": "dev-medium", "files": ["guides/explicit.md"]}
                        contracts.prepare_request(declaration(tmp_path), request, scope=scope)
                        assert request["taskKind"] == "guide"
                    if case_id == 'test_read_only_roles_keep_trusted_unit_domain_selection':
                        role = values['role']
                        request = {"role": role, "files": []}
                        contracts.prepare_request(declaration(tmp_path), request, scope=["packages/a.py"])
                        assert request["taskKind"] == "package"
                        assert request["files"] == []
                    if case_id == 'test_explicit_kind_still_disambiguates_the_trusted_unit_scope':
                        adapter = declaration(tmp_path)
                        adapter["taskContracts"]["other"] = {"allowedPaths": ["packages/**"]}
                        request = {"role": "code-reviewer", "taskKind": "package", "files": []}
                        contracts.prepare_request(adapter, request, scope=["packages/a.py"])
                        assert request["taskKind"] == "package"
                    if case_id == 'test_global_capability_requirements_also_apply_without_task_kind':
                        request = {"role": "researcher"}
                        contracts.prepare_request({"requirements": {"workerCapabilities": ["read.file"]}}, request)
                        assert request["requiredCapabilities"] == ["read.file"]


def test_task_contract_4(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_actual_role_name_cannot_bypass_selected_task_contract', [{'role': role} for role in ['chef:dev-medium', 'unrelated-builder']]),
        ('test_exact_task_role_remains_accepted', [{}]),
        ('test_normalized_review_capability_can_retain_declared_audit_role', [{}]),
        ('test_explicit_task_rejects_files_outside_scope', [{}]),
        ('test_ambiguous_automatic_selection_requires_explicit_kind', [{}]),
        ('test_declared_contracts_do_not_fall_back_for_uncovered_or_mixed_files', [{'files': files} for files in [['unclassified/a.py'], ['packages/a.py', 'guides/a.md']]]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('task_contract_4', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_actual_role_name_cannot_bypass_selected_task_contract':
                        role = values['role']
                        request = {"role": "dev-medium", "files": ["packages/a.py"], "actualRole": role}
                        with pytest.raises(ValueError, match="actualRole cannot override"):
                            contracts.prepare_request(declaration(tmp_path), request)
                    if case_id == 'test_exact_task_role_remains_accepted':
                        request = {"role": "dev-medium", "files": ["packages/a.py"], "actualRole": "package-builder"}
                        contracts.prepare_request(declaration(tmp_path), request)
                        assert bindings.request_adapter(declaration(tmp_path), request)["roles"]["implement"] == "package-builder"
                    if case_id == 'test_normalized_review_capability_can_retain_declared_audit_role':
                        adapter = declaration(tmp_path)
                        adapter["taskContracts"]["package"]["roles"]["audit"] = "package-auditor"
                        request = {"role": "code-reviewer", "taskKind": "package", "files": [], "actualRole": "package-auditor"}
                        contracts.prepare_request(adapter, request)
                    if case_id == 'test_explicit_task_rejects_files_outside_scope':
                        with pytest.raises(ValueError, match="outside the selected task"):
                            contracts.prepare_request(declaration(tmp_path), {"role": "dev-medium", "taskKind": "package", "files": ["guides/a.md"]})
                    if case_id == 'test_ambiguous_automatic_selection_requires_explicit_kind':
                        adapter = declaration(tmp_path)
                        adapter["taskContracts"]["other"] = {"allowedPaths": ["packages/**"]}
                        with pytest.raises(ValueError, match="multiple taskContracts"):
                            contracts.prepare_request(adapter, {"role": "dev-medium", "files": ["packages/a.py"]})
                        contracts.prepare_request(adapter, {"role": "dev-medium", "taskKind": "package", "files": ["packages/a.py"]})
                    if case_id == 'test_declared_contracts_do_not_fall_back_for_uncovered_or_mixed_files':
                        files = values['files']
                        with pytest.raises(ValueError, match="do not fit one declared task"):
                            contracts.prepare_request(declaration(tmp_path), {"role": "dev-medium", "files": files})


def test_task_contract_5(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_adapters_without_task_contracts_keep_existing_role_selection', [{}]),
        ('test_task_scope_does_not_accept_escape_spellings', [{'path': path} for path in ['../outside.py', '/absolute.py', 'C:/absolute.py', 'packages/../outside.py']]),
        ('test_scope_uses_the_execution_platform_path_separators', [{'path_module': path_module, 'accepted': accepted} for path_module, accepted in [(posixpath, False), (ntpath, True)]]),
        ('test_excluded_paths_remove_automatic_routing_overlap', [{}]),
        ('test_explicit_task_and_role_cannot_bypass_excluded_paths', [{'actual_role': actual_role} for actual_role in [None, 'package-builder', 'chef:dev-medium']]),
        ('test_mixed_included_and_excluded_files_need_separate_assignments', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('task_contract_5', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_adapters_without_task_contracts_keep_existing_role_selection':
                        request = {"role": "dev-medium", "files": ["unclassified/a.py"], "actualRole": "chef:dev-medium"}
                        contracts.prepare_request({"roles": {"implement": "default-builder"}}, request)
                        assert "taskKind" not in request
                    if case_id == 'test_task_scope_does_not_accept_escape_spellings':
                        path = values['path']
                        with pytest.raises(ValueError, match="relative|components"):
                            contracts.prepare_request(declaration(tmp_path), {"role": "dev-medium", "taskKind": "package", "files": [path]})
                    if case_id == 'test_scope_uses_the_execution_platform_path_separators':
                        path_module = values['path_module']
                        accepted = values['accepted']
                        monkeypatch.setattr(contracts, "os", SimpleNamespace(path=path_module))
                        adapter = {"taskContracts": {"package": {"allowedPaths": ["packages/**"]}}}
                        request = {"role": "dev-medium", "taskKind": "package", "files": [r"packages\outside.py"]}
                        if accepted:
                            contracts.prepare_request(adapter, request)
                        else:
                            with pytest.raises(ValueError, match="outside the selected task"):
                                contracts.prepare_request(adapter, request)
                    if case_id == 'test_excluded_paths_remove_automatic_routing_overlap':
                        adapter = declaration(tmp_path)
                        adapter["taskContracts"]["package"]["excludedPaths"] = ["packages/cache/**"]
                        adapter["taskContracts"]["cache"] = {
                            "allowedPaths": ["packages/cache/**"], "roles": {"implement": "cache-builder"},
                        }
                        request = {"role": "dev-medium", "files": ["packages/cache/a.py"]}
                        contracts.prepare_request(adapter, request)
                        assert request["taskKind"] == "cache"
                        assert contracts.task_roles(adapter, request)["implement"] == "cache-builder"
                    if case_id == 'test_explicit_task_and_role_cannot_bypass_excluded_paths':
                        actual_role = values['actual_role']
                        adapter = declaration(tmp_path)
                        adapter["taskContracts"]["package"]["excludedPaths"] = ["packages/cache/**"]
                        request = {"role": "dev-medium", "taskKind": "package", "files": ["packages/cache/a.py"]}
                        if actual_role is not None:
                            request["actualRole"] = actual_role
                        with pytest.raises(ValueError, match="outside the selected task"):
                            contracts.prepare_request(adapter, request)
                        with pytest.raises(ValueError, match="outside the selected task"):
                            bindings.request_adapter(adapter, request)
                    if case_id == 'test_mixed_included_and_excluded_files_need_separate_assignments':
                        adapter = declaration(tmp_path)
                        adapter["taskContracts"]["package"]["excludedPaths"] = ["packages/cache/**"]
                        with pytest.raises(ValueError, match="do not fit one declared task"):
                            contracts.prepare_request(adapter, {"role": "dev-medium", "files": ["packages/a.py", "packages/cache/b.py"]})
