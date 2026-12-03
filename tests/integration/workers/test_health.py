"""Shared role compilation and optional provider maintenance without model calls."""
import json
import os
import sys
from pathlib import Path

import pytest

from chef.health import service
from chef.infrastructure import user_config
from chef.roles import bindings
from chef.workers import admission, backends, role_settings


def make_project(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    monkeypatch.setattr(user_config, "path", lambda: tmp_path / "home/config.json")
    monkeypatch.setenv("CHEF_WORKERS_HOME", str(tmp_path / "workers"))
    role_settings.ensure_global()
    return root


@pytest.fixture
def project(tmp_path, monkeypatch):
    return make_project(tmp_path, monkeypatch)


def definition(root):
    path = root / "reader.toml"
    path.write_text('model = "old-model"\nmodel_reasoning_effort = "low"\ndeveloper_instructions = "Read assigned files."\n')
    return path


def adapter(root):
    return {"roles": {"research": "example-reader"}, "slots": {"codexAgentConfigs": {
        "example-reader": {"configFile": str(definition(root)), "description": "Reader"}}},
        "workers": {"mode": "codex", "runtimes": ["codex"]}}

























def test_extension_provider_uses_current_host_and_fingerprints_execution_authority(project, monkeypatch):
    entrypoint = project.parent / "registered-extension.py"
    entrypoint.write_text("""import json, sys
from pathlib import Path
import chef
request = json.load(sys.stdin)
print(json.dumps({'schema': 1, 'project': request['project'], 'status': 'healthy',
                  'watch': [str(Path(request['project']) / 'generated.txt')],
                  'arguments': sys.argv[1:], 'loadedChef': str(Path(chef.__file__).resolve())}))
""", encoding="utf-8")
    (project / "generated.txt").write_text("existing generated output")
    shadow = project / "chef"
    shadow.mkdir()
    (shadow / "__init__.py").write_text("raise RuntimeError('workspace package shadow was imported')")
    arguments = ["--literal", "$(not-executed); 한글", ""]
    spec = {"id": "declared", "extension": service.extension_host.declaration(entrypoint, arguments)}
    assert service.provider_specs({"health": {"providers": [spec]}}) == [spec]
    calls = []
    original = service.cli_process.run

    def observe(argv, *args, **options):
        calls.append(list(argv))
        return original(argv, *args, **options)

    monkeypatch.setattr(service.cli_process, "run", observe)
    first = service.provider(spec, project, "codex", repair=True, context={})
    assert first["arguments"] == arguments
    assert Path(first["loadedChef"]) == Path(service.__file__).parents[1] / "__init__.py"
    assert calls == [service.extension_host.resolve(spec, legacy_key="command")]
    assert "command" not in spec and "extension_host.py" not in json.dumps(spec)
    assert service.provider(spec, project, "codex", repair=True, context={})["cached"]
    entrypoint.write_text(entrypoint.read_text() + "\n# new registered code bytes\n")
    assert not service.provider(spec, project, "codex", repair=True, context={}).get("cached")
    assert len(calls) == 2
    monkeypatch.setattr(service, "execution_digest", lambda: "different-current-core-bytes")
    assert not service.provider(spec, project, "codex", repair=True, context={}).get("cached")
    assert len(calls) == 3

from tests.support import scenario


def test_managed_health_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_native_registration_alone_supplies_worker_definition', [{}]),
        ('test_conflicting_declarations_fail_before_any_write', [{}]),
        ('test_disabled_runtime_does_not_require_launch_context', [{}]),
        ('test_global_headers_compile_without_changing_role_body_or_source', [{}]),
        ('test_provider_is_optional_and_inspection_creates_no_cache', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('managed_health_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    project = make_project(tmp_path, monkeypatch)
                    if case_id == 'test_native_registration_alone_supplies_worker_definition':
                        value = adapter(project)
                        path, custom = backends.definition_path("codex", "researcher", bindings.settings(value, project))
                        assert custom and path == project / "reader.toml"
                        assert bindings.native_entries(value, project)[0][1] == str(path)
                    if case_id == 'test_conflicting_declarations_fail_before_any_write':
                        value = adapter(project)
                        value["workers"]["roleDefinitions"] = {"codex": {"example-reader": str(project / "different.toml")}}
                        with pytest.raises(ValueError, match="conflict"):
                            bindings.settings(value, project)
                        assert not service.state_directory(project).exists()
                    if case_id == 'test_disabled_runtime_does_not_require_launch_context':
                        value = {"slots": {"codexAgentConfigs": {"chef:researcher": {
                            "configFile": "{unknown}/reader.toml", "description": "Reader"}}}}
                        bindings.settings(value, project, runtimes=("claude",))
                        with pytest.raises(ValueError, match="launch context"):
                            bindings.settings(value, project, runtimes=("codex",))
                    if case_id == 'test_global_headers_compile_without_changing_role_body_or_source':
                        value = adapter(project)
                        source = (project / "reader.toml").read_bytes()
                        first = service.run(project, "codex", adapter=value, roles=("researcher",))
                        assert first["status"] == "stale" and not service.state_directory(project).exists()
                        second = service.run(project, "codex", adapter=value, roles=("researcher",), repair=True)
                        assert second["status"] == "repaired"
                        path = Path(second["roleDefinitions"]["codex"]["researcher"])
                        rendered = backends.read_definition("codex", path)
                        assert rendered["instructions"] == backends.read_definition("codex", project / "reader.toml")["instructions"]
                        assert (project / "reader.toml").read_bytes() == source
                        assert service.run(project, "codex", adapter=value, roles=("researcher",), repair=True)["status"] == "healthy"
                        path.unlink()
                        assert service.run(project, "codex", adapter=value, roles=("researcher",), repair=True)["status"] == "repaired"
                    if case_id == 'test_provider_is_optional_and_inspection_creates_no_cache':
                        result = service.run(project, "codex", adapter={}, materialize=False)
                        assert result["status"] == "healthy" and not result["executionChecked"]
                        assert result["providers"] == [] and not service.state_directory(project).exists()
                        assert not admission.project_path(project).parent.exists()


def test_managed_health_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_provider_cache_watches_files_directories_and_disappearing_outputs', [{}]),
        ('test_stale_provider_never_repairs_an_in_use_project', [{'status': status} for status in ['running', 'reserved', 'needs-inspection']]),
        ('test_pending_host_reload_survives_cached_configuration_result', [{}]),
        ('test_administrative_provider_repair_keeps_previous_session_reload_pending', [{}]),
        ('test_old_reservation_is_fenced_by_current_mission_owner_without_rewriting_jobs', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('managed_health_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    project = make_project(tmp_path, monkeypatch)
                    if case_id == 'test_provider_cache_watches_files_directories_and_disappearing_outputs':
                        output = project / "output.txt"
                        versions = project / "versions"
                        versions.mkdir()
                        spec = {"id": "example", "command": [os.path.abspath("example-python"), "provider.py"]}
                        calls = []

                        def invoke(_spec, _project, _runtime, action, _context):
                            calls.append(action)
                            if action == "repair":
                                output.write_text("generated")
                            return {"schema": 1, "project": str(project), "status": "healthy" if output.exists() else "stale",
                                    "watch": [str(output), str(versions)]}

                        monkeypatch.setattr(service, "invoke_provider", invoke)
                        assert service.provider(spec, project, "codex", repair=True, context={})["status"] == "healthy"
                        assert calls == ["inspect", "repair"]
                        assert service.provider(spec, project, "codex", repair=True, context={})["cached"]
                        (versions / "next").mkdir()
                        service.provider(spec, project, "codex", repair=True, context={})
                        assert calls[-1] == "inspect" and len(calls) == 3
                        output.unlink()
                        service.provider(spec, project, "codex", repair=True, context={})
                        assert calls[-2:] == ["inspect", "repair"]
                    if case_id == 'test_stale_provider_never_repairs_an_in_use_project':
                        status = values['status']
                        path = Path(os.environ["CHEF_WORKERS_HOME"]) / "registry.json"
                        path.parent.mkdir()
                        path.write_text(json.dumps({"jobs": {"job": {"status": status, "request": {"project": str(project)}}}}))
                        calls = []
                        monkeypatch.setattr(service, "invoke_provider", lambda *args: calls.append(args[3]) or {"status": "stale"})
                        result = service.provider({"id": "example", "command": [os.path.abspath("python")]}, project, "codex", repair=True, context={})
                        assert result["status"] == "busy" and calls == ["inspect"]
                    if case_id == 'test_pending_host_reload_survives_cached_configuration_result':
                        value = adapter(project)
                        value["health"] = {"providers": [{"id": "example", "command": [os.path.abspath("python")]}]}
                        monkeypatch.setattr(service, "provider", lambda *a, **k: {"status": "repaired", "rolesChanged": True})
                        monkeypatch.setattr(service.configuration, "locate", lambda *a: type("Located", (), {"project": str(project), "adapter_path": "adapter"})())
                        monkeypatch.setattr(service.configuration, "read_adapter", lambda *a: value)
                        first = service.run(project, "codex", adapter=value, repair=True, roles=("researcher",), request={"ownerSession": "old"})
                        assert first["reloadRequired"]
                        monkeypatch.setattr(service, "provider", lambda *a, **k: {"status": "healthy", "cached": True})
                        assert service.run(project, "codex", adapter=value, repair=True, roles=("researcher",), request={"ownerSession": "old"})["reloadRequired"]
                        assert not service.run(project, "codex", adapter=value, repair=True, roles=("researcher",), request={"ownerSession": "new"})["reloadRequired"]
                        settings = {"nativeReloadRequired": True, "projectRoles": {"research": "example-reader"}}
                        assert backends.observed_native_settings("codex", "researcher", settings)["model"] == "unobserved"
                        settings["observedNativeRoles"] = {"example-reader": {"model": "observed", "effort": "high"}}
                        assert backends.observed_native_settings("codex", "researcher", settings)["model"] == "observed"
                    if case_id == 'test_administrative_provider_repair_keeps_previous_session_reload_pending':
                        value = adapter(project)
                        value["health"] = {"providers": [{"id": "example", "command": [os.path.abspath("python")]}]}
                        monkeypatch.setattr(service, "provider", lambda *a, **k: {"status": "healthy", "cached": True,
                                                                               "reloadSessions": {"codex": ["previous"]}})
                        monkeypatch.setattr(service.configuration, "locate", lambda *a: type("Located", (), {"project": str(project), "adapter_path": "adapter"})())
                        monkeypatch.setattr(service.configuration, "read_adapter", lambda *a: value)
                        assert service.run(project, "codex", adapter=value, repair=True, roles=("researcher",),
                                           request={"ownerSession": "previous"})["reloadRequired"]
                        assert not service.run(project, "codex", adapter=value, repair=True, roles=("researcher",),
                                               request={"ownerSession": "new"})["reloadRequired"]
                    if case_id == 'test_old_reservation_is_fenced_by_current_mission_owner_without_rewriting_jobs':
                        path = Path(os.environ["CHEF_WORKERS_HOME"]) / "registry.json"
                        path.parent.mkdir()
                        path.write_text(json.dumps({"jobs": {"old": {"status": "reserved", "request": {
                            "project": str(project), "mission": "previous", "ownerSession": "previous-owner", "ownerRuntime": "codex"}}}}))
                        state = project / "state"
                        state.mkdir()
                        active = state / "ACTIVE"
                        active.write_text(json.dumps({"id": "current", "session": "current-owner", "runtime": "codex"}))
                        monkeypatch.setattr(service.configuration, "locate", lambda *a: type("Located", (), {"adapter_path": "adapter"})())
                        monkeypatch.setattr(service.configuration, "read_adapter", lambda *a: {"paths": {"stateDir": "state"}})
                        before = path.read_bytes()
                        assert not service.busy(project)
                        assert path.read_bytes() == before
                        active.write_text(json.dumps({"id": "previous", "session": "previous-owner", "runtime": "codex"}))
                        assert service.busy(project)
                        active.write_text("{")
                        assert service.busy(project)


def test_managed_health_3(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_busy_project_allows_new_compiled_paths_but_defers_replacement_and_recovery', [{}]),
        ('test_provider_inspection_changes_only_internal_execution_protection', [{}]),
        ('test_provider_can_require_semantic_inspection_instead_of_file_cache', [{}]),
        ('test_invalid_extension_provider_declaration_fails_before_execution', [{'extension': extension} for extension in [{}, {'entrypoint': 'relative.py'}, {'entrypoint': '/missing-provider.py'}, {'entrypoint': '/missing-provider.py', 'arguments': 'not-an-array'}]]),
        ('test_ambiguous_provider_declaration_and_mid_execution_authority_change_are_rejected', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('managed_health_3', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    project = make_project(tmp_path, monkeypatch)
                    if case_id == 'test_busy_project_allows_new_compiled_paths_but_defers_replacement_and_recovery':
                        value = adapter(project)
                        first = service.run(project, "codex", adapter=value, roles=("researcher",), repair=True)
                        old = Path(first["roleDefinitions"]["codex"]["researcher"])
                        old_content = old.read_bytes()
                        index = Path(os.environ["CHEF_WORKERS_HOME"]) / "registry.json"
                        index.parent.mkdir(exist_ok=True)
                        active = {"jobs": {"active": {"status": "running", "request": {"project": str(project)}}}}
                        index.write_text(json.dumps(active))
                        source = project / "reader.toml"
                        source.write_text(source.read_text().replace("Read assigned files.", "Read the assigned changed source."))
                        added = service.run(project, "codex", adapter=value, roles=("researcher",), repair=True)
                        assert added["status"] == "repaired"
                        target = Path(added["roleDefinitions"]["codex"]["researcher"])
                        assert target != old and old.read_bytes() == old_content
                        desired = target.read_bytes()
                        target.write_bytes(b"damaged compiled role")
                        assert service.run(project, "codex", adapter=value, roles=("researcher",), repair=True)["status"] == "busy"
                        assert target.read_bytes() == b"damaged compiled role"
                        index.write_text(json.dumps({"jobs": {}}))
                        assert service.run(project, "codex", adapter=value, roles=("researcher",), repair=True)["status"] == "repaired"
                        assert target.read_bytes() == desired
                        directory = next((service.state_directory(project) / "generations").iterdir())
                        journal = directory / "transaction.json"
                        journal.write_text(json.dumps({"schema": 1, "owner": "chef-roles-v1", "phase": "prepared", "entries": []}))
                        index.write_text(json.dumps(active))
                        assert service.run(project, "codex", adapter=value, roles=("researcher",), repair=True)["status"] == "busy"
                        assert journal.exists()
                        index.write_text(json.dumps({"jobs": {}}))
                        assert service.run(project, "codex", adapter=value, roles=("researcher",), repair=True)["status"] == "healthy"
                        assert not journal.exists()
                    if case_id == 'test_provider_inspection_changes_only_internal_execution_protection':
                        source = project / "source.txt"
                        source.write_text("existing source", encoding="utf-8")
                        before = source.read_bytes(), user_config.path().read_bytes()
                        spec = {"id": "example", "command": [os.path.abspath("sample-cli")]}
                        marker = admission.project_path(project).with_name("provider-operation.json")

                        def invoke(*args):
                            assert marker.is_file()
                            return {"schema": 1, "project": str(project), "status": "healthy", "watch": [str(source)]}

                        monkeypatch.setattr(service, "invoke_provider", invoke)
                        assert service.provider(spec, project, "codex", repair=False, context={})["status"] == "healthy"
                        assert (source.read_bytes(), user_config.path().read_bytes()) == before
                        assert not service.state_directory(project).exists()
                        assert not marker.exists()
                        assert admission.project_path(project).with_name("worker-stores.json").is_file()
                    if case_id == 'test_provider_can_require_semantic_inspection_instead_of_file_cache':
                        calls = []
                        spec = {"id": "semantic", "command": [os.path.abspath("sample-cli")]}

                        def invoke(*args):
                            calls.append(args[3])
                            return {"schema": 1, "project": str(project), "status": "healthy", "cacheable": False}

                        monkeypatch.setattr(service, "invoke_provider", invoke)
                        for _ in range(2):
                            assert service.provider(spec, project, "codex", repair=True, context={})["status"] == "healthy"
                        assert calls == ["inspect", "inspect"]
                        assert not (service.state_directory(project) / "providers/semantic.json").exists()
                    if case_id == 'test_invalid_extension_provider_declaration_fails_before_execution':
                        extension = values['extension']
                        with pytest.raises(ValueError):
                            service.provider_specs({"health": {"providers": [{"id": "invalid", "extension": extension}]}})
                    if case_id == 'test_ambiguous_provider_declaration_and_mid_execution_authority_change_are_rejected':
                        entrypoint = project.parent / "registered-extension.py"
                        entrypoint.write_text("pass\n")
                        spec = {"id": "declared", "extension": service.extension_host.declaration(entrypoint)}
                        with pytest.raises(ValueError, match="cannot be combined"):
                            service.provider_specs({"health": {"providers": [{**spec, "command": [sys.executable]}]}})

                        def changed(*args):
                            entrypoint.write_text("# registered source changed while running\n")
                            return {"status": "healthy", "watch": [str(project / "generated.txt")]}

                        monkeypatch.setattr(service, "invoke_provider", changed)
                        with pytest.raises(ValueError, match="execution authority changed"):
                            service.provider(spec, project, "codex", repair=True, context={})
                        assert not (service.state_directory(project) / "providers/declared.json").exists()
