"""Effective routing, optional backends and host observation without external services."""

import json
from pathlib import Path

import pytest

from chef.cli import doctor
from chef.infrastructure import user_config
from chef.workers import backends, controller, policy, preflight


def make_environment(tmp_path, monkeypatch):
    config = tmp_path / "home/config.json"
    config.parent.mkdir()
    monkeypatch.setattr(user_config, "path", lambda: config)
    monkeypatch.delenv("CHEF_WORKERS_MODE", raising=False)
    monkeypatch.setattr(backends, "auth", lambda *_: pytest.fail("static checks must not authenticate"))
    return config


@pytest.fixture
def environment(tmp_path, monkeypatch):
    return make_environment(tmp_path, monkeypatch)


def configure(path, workers):
    path.write_text(json.dumps({"workers": workers}), encoding="utf-8")


def role_file(tmp_path, runtime):
    path = tmp_path / (runtime + (".toml" if runtime == "codex" else ".md"))
    path.write_text('developer_instructions = "Inspect assigned inputs."\n' if runtime == "codex"
                    else '---\nmodel: inherit\neffort: high\n---\nInspect assigned inputs.\n', encoding="utf-8")
    return str(path)


def inspect(adapter, runtime):
    report = doctor.Report()
    doctor.check_worker_roles(report, "plain", adapter, [], runtime)
    return report

from tests.support import scenario


def test_backend_preflight_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_single_service_never_requires_other_host_definitions', [{'owner': owner, 'target': target} for owner in ['claude', 'codex', 'grok'] for target in ['claude', 'codex', 'grok']]),
        ('test_global_role_route_controls_required_definitions', [{'owner': owner, 'target': target} for owner in ['claude', 'codex', 'grok'] for target in ['claude', 'codex', 'grok']]),
        ('test_profile_selection_controls_required_service', [{'target': target} for target in ['claude', 'codex', 'grok']]),
        ('test_disabled_service_and_disallowed_roles_are_not_required', [{}]),
        ('test_auto_candidate_failure_warns_when_an_allowed_definition_remains', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('backend_preflight_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    environment = make_environment(tmp_path, monkeypatch)
                    if case_id == 'test_single_service_never_requires_other_host_definitions':
                        owner = values['owner']
                        target = values['target']
                        configure(environment, {"mode": target, "runtimes": [target]})
                        adapter = {"roles": {"research": "project-reader"},
                                   "workers": {"roleDefinitions": {target: {"project-reader": role_file(tmp_path, target)}}}}
                        report = inspect(adapter, owner)
                        assert not report.failed
                        assert not any(row["level"] == "WARN" for row in report.rows)
                    if case_id == 'test_global_role_route_controls_required_definitions':
                        owner = values['owner']
                        target = values['target']
                        configure(environment, {"roleRouting": {"code-reviewer": {"runtime": target}}})
                        adapter = {"roles": {"review": "project-auditor"}, "workers": {
                            "roleDefinitions": {target: {"project-auditor": role_file(tmp_path, target)}}}}
                        report = inspect(adapter, owner)
                        assert not report.failed
                        assert not any(row["level"] == "WARN" for row in report.rows)
                    if case_id == 'test_profile_selection_controls_required_service':
                        target = values['target']
                        configure(environment, {"profiles": {"selected": {"runtime": target}}, "allowedProfiles": ["selected"]})
                        adapter = {"roles": {"research": "project-reader"}, "workers": {
                            "roleDefinitions": {target: {"project-reader": role_file(tmp_path, target)}}}}
                        report = inspect(adapter, "codex")
                        assert not report.failed
                        assert not any(row["level"] == "WARN" for row in report.rows)
                    if case_id == 'test_disabled_service_and_disallowed_roles_are_not_required':
                        configure(environment, {"mode": "codex", "runtimes": ["codex"]})
                        adapter = {"roles": {"review": "unused-auditor"}, "agents": {"allow": ["chef:researcher"]},
                                   "workers": {"roleDefinitions": {"grok": {"spare-reader": str(tmp_path / "missing.md")}}}}
                        report = inspect(adapter, "claude")
                        assert not report.failed
                        assert any("not selected" in row["text"] for row in report.rows)
                    if case_id == 'test_auto_candidate_failure_warns_when_an_allowed_definition_remains':
                        configure(environment, {"runtimes": ["claude", "codex"]})
                        adapter = {"roles": {"research": "project-reader"}, "workers": {
                            "roleDefinitions": {"claude": {"project-reader": role_file(tmp_path, "claude")}}}}
                        report = inspect(adapter, "codex")
                        assert not report.failed
                        assert any(row["level"] == "WARN" and "codex" in row["text"] for row in report.rows)


def test_backend_preflight_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_missing_native_custom_definition_requires_observation', [{}]),
        ('test_missing_external_custom_definition_fails', [{}]),
        ('test_preflight_uses_one_global_snapshot', [{}]),
        ('test_static_selection_agrees_with_actual_dispatch_candidates', [{}]),
        ('test_hermes_external_backend_does_not_require_native_project_contracts', [{'backend': backend} for backend in ['codex', 'claude']]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('backend_preflight_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    environment = make_environment(tmp_path, monkeypatch)
                    if case_id == 'test_missing_native_custom_definition_requires_observation':
                        configure(environment, {"mode": "native", "runtimes": ["codex"]})
                        report = inspect({"roles": {"research": "host-reader"}}, "codex")
                        assert not report.failed
                        assert any(row["level"] == "WARN" and "running host" in row["text"] for row in report.rows)
                    if case_id == 'test_missing_external_custom_definition_fails':
                        configure(environment, {"mode": "claude", "runtimes": ["claude"]})
                        report = inspect({"roles": {"research": "project-reader"}}, "codex")
                        assert report.failed
                    if case_id == 'test_preflight_uses_one_global_snapshot':
                        calls = []

                        def read():
                            calls.append(True)
                            return {"workers": {"mode": "codex", "runtimes": ["codex"]}} if len(calls) == 1 else {"workers": "changed"}

                        monkeypatch.setattr(user_config, "read", read)
                        rows = preflight.inspect({}, "claude")
                        assert calls == [True]
                        assert all(row["level"] == "OK" for row in rows)
                    if case_id == 'test_static_selection_agrees_with_actual_dispatch_candidates':
                        configure(environment, {"mode": "claude", "runtimes": ["claude"]})
                        adapter = {"roles": {"research": "project-reader"}, "workers": {
                            "roleDefinitions": {"claude": {"project-reader": role_file(tmp_path, "claude")}}}}
                        selected = policy.resolve({}, adapter["workers"], owner_runtime="codex", role="researcher")
                        request = {"role": "researcher", "actualRole": "project-reader", "project": str(tmp_path),
                                   "allowedRuntimes": selected["allowedRuntimes"], "hostRoles": [], "hostTools": [],
                                   "managedExecution": True, "resolvedRoleSettings": {
                                       "claude": {"model": "inherit", "effort": "high", "sources": {}}}}
                        monkeypatch.setattr(backends, "auth", lambda *_: None)
                        candidates = controller.available_candidates(adapter, request, {"runtime": "codex"})
                        assert [row["runtime"] for row in candidates if row["available"]] == ["claude"]
                        assert not inspect(adapter, "codex").failed
                    if case_id == 'test_hermes_external_backend_does_not_require_native_project_contracts':
                        backend = values['backend']
                        adapter = {"workers": {"backend": backend, "roleContracts": {"researcher": "not consumed"},
                                               "roleDefinitions": {"grok": {"unused": "/nonexistent"}}}}
                        assert not inspect(adapter, "hermes").failed


def test_backend_preflight_3(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_hermes_native_source_only_contract_requires_workspace', [{}]),
        ('test_empty_malformed_hermes_native_contract_is_not_ignored', [{'settings': settings} for settings in [{'roleContracts': []}, {'roleContracts': None}, {'readOnlySources': []}]]),
        ('test_unused_prefixed_definition_does_not_report_the_bundled_fallback_as_valid', [{}]),
        ('test_invalid_selected_mapping_is_a_structured_resolver_error', [{'definitions': definitions} for definitions in [[], {'codex': []}, {'codex': {'researcher': None}}]]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('backend_preflight_3', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    environment = make_environment(tmp_path, monkeypatch)
                    if case_id == 'test_hermes_native_source_only_contract_requires_workspace':
                        adapter = {"workers": {"readOnlySources": {"/nonexistent": "0" * 64}}}
                        assert inspect(adapter, "hermes").failed
                    if case_id == 'test_empty_malformed_hermes_native_contract_is_not_ignored':
                        settings = values['settings']
                        assert inspect({"workers": settings}, "hermes").failed
                    if case_id == 'test_unused_prefixed_definition_does_not_report_the_bundled_fallback_as_valid':
                        configure(environment, {"mode": "codex", "runtimes": ["codex"]})
                        report = inspect({"workers": {"roleDefinitions": {"codex": {"chef:researcher": "/missing.toml"}}}}, "codex")
                        assert not report.failed
                        assert any(row["level"] == "WARN" and "prefix" in row["text"] for row in report.rows)
                    if case_id == 'test_invalid_selected_mapping_is_a_structured_resolver_error':
                        definitions = values['definitions']
                        with pytest.raises(ValueError, match="worker role definition"):
                            backends.definition_path("codex", "researcher", {"roleDefinitions": definitions})
