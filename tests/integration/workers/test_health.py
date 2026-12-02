"""Shared role compilation and optional provider maintenance without model calls."""
import json
import os
from pathlib import Path

import pytest

from chef.health import service
from chef.infrastructure import user_config
from chef.roles import bindings
from chef.workers import backends, role_settings


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    monkeypatch.setattr(user_config, "path", lambda: tmp_path / "home/config.json")
    monkeypatch.setenv("CHEF_WORKERS_HOME", str(tmp_path / "workers"))
    role_settings.ensure_global()
    return root


def definition(root):
    path = root / "reader.toml"
    path.write_text('model = "old-model"\nmodel_reasoning_effort = "low"\ndeveloper_instructions = "Read assigned files."\n')
    return path


def adapter(root):
    return {"roles": {"research": "example-reader"}, "slots": {"codexAgentConfigs": {
        "example-reader": {"configFile": str(definition(root)), "description": "Reader"}}},
        "workers": {"mode": "codex", "runtimes": ["codex"]}}


def test_native_registration_alone_supplies_worker_definition(project):
    value = adapter(project)
    path, custom = backends.definition_path("codex", "researcher", bindings.settings(value, project))
    assert custom and path == project / "reader.toml"
    assert bindings.native_entries(value, project)[0][1] == str(path)


def test_conflicting_declarations_fail_before_any_write(project):
    value = adapter(project)
    value["workers"]["roleDefinitions"] = {"codex": {"example-reader": str(project / "different.toml")}}
    with pytest.raises(ValueError, match="conflict"):
        bindings.settings(value, project)
    assert not service.state_directory(project).exists()


def test_disabled_runtime_does_not_require_launch_context(project):
    value = {"slots": {"codexAgentConfigs": {"chef:researcher": {
        "configFile": "{unknown}/reader.toml", "description": "Reader"}}}}
    bindings.settings(value, project, runtimes=("claude",))
    with pytest.raises(ValueError, match="launch context"):
        bindings.settings(value, project, runtimes=("codex",))


def test_global_headers_compile_without_changing_role_body_or_source(project):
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


def test_provider_is_optional_and_inspection_creates_no_cache(project):
    result = service.run(project, "codex", adapter={}, materialize=False)
    assert result["status"] == "healthy" and not result["executionChecked"]
    assert result["providers"] == [] and not service.state_directory(project).exists()


def test_provider_cache_watches_files_directories_and_disappearing_outputs(project, monkeypatch):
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


@pytest.mark.parametrize("status", ["running", "reserved", "needs-inspection"])
def test_stale_provider_never_repairs_an_in_use_project(project, monkeypatch, status):
    path = Path(os.environ["CHEF_WORKERS_HOME"]) / "registry.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"jobs": {"job": {"status": status, "request": {"project": str(project)}}}}))
    calls = []
    monkeypatch.setattr(service, "invoke_provider", lambda *args: calls.append(args[3]) or {"status": "stale"})
    result = service.provider({"id": "example", "command": [os.path.abspath("python")]}, project, "codex", repair=True, context={})
    assert result["status"] == "busy" and calls == ["inspect"]


def test_pending_host_reload_survives_cached_configuration_result(project, monkeypatch):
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


def test_administrative_provider_repair_keeps_previous_session_reload_pending(project, monkeypatch):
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


def test_old_reservation_is_fenced_by_current_mission_owner_without_rewriting_jobs(project, monkeypatch):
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
