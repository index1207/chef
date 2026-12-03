"""Native task policy uses invented unit scopes and explicit role aliases."""

import hashlib
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from chef.guards import adapters, mission
from chef.infrastructure import user_config
from chef.mission.contracts import UNIT_HEADER
from chef.runtimes.hermes import contracts, native, plugin, workers


def fingerprint(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def make_project(tmp_path, monkeypatch):
    root = tmp_path / "sample workspace"
    root.mkdir()
    folder = root / "state/sample-mission"
    folder.mkdir(parents=True)
    (folder / "mission.md").write_text("# Invented task\n", encoding="utf-8")
    write_json(root / "state/ACTIVE", {"id": "sample-mission", "session": "sample-owner", "runtime": "hermes"})
    guide = tmp_path.resolve() / "approved-guide.md"
    guide.write_text("Selected external reference.", encoding="utf-8")
    definition = root / ".codex/agents/package-builder.toml"
    definition.parent.mkdir(parents=True)
    definition.write_text('developer_instructions = "Use only the selected package contract."\n', encoding="utf-8")
    descriptor = {"path": ".codex/agents/package-builder.toml", "sha256": fingerprint(definition), "modelPolicy": "inherit"}
    adapter = {
        "schema": 1, "paths": {"stateDir": "state"}, "agents": {"allow": ["chef:*"]},
        "roles": {"implementSmall": "chef:dev-small", "research": "chef:researcher"},
        "workers": {"backend": "hermes", "roleContracts": {"dev-small": descriptor, "package-builder": descriptor},
                    "hermesRoles": {"dev-small": {"model": "sample-model", "provider": "sample-provider"}}},
        "taskContracts": {
            "package": {"allowedPaths": ["packages/**"], "excludedPaths": ["packages/cache/**"],
                        "roles": {"implementSmall": "package-builder"},
                        "readOnlySources": {str(guide): fingerprint(guide)}},
            "workspace": {"allowedPaths": ["notes/**"], "roles": {"implementSmall": "chef:dev-small"}},
        },
    }
    selected = root / ".hermes/orchestrator/adapter.json"
    write_json(selected, adapter)
    for name in ("HAN_ADAPTERS_DIR", "HAN_REPO", "CLAUDE_PROJECT_DIR", workers.WORKER_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profile"))
    monkeypatch.setattr(user_config, "path", lambda: tmp_path / "chef-config/config.json")
    monkeypatch.setattr(adapters, "in_place_adapters_dir", lambda: str(tmp_path / "missing"))

    def unit(files):
        row = {key: "-" for key in UNIT_HEADER}
        row.update(id="M1", files=json.dumps(files), timebox="10", status="doing")
        (folder / "units.tsv").write_text("\t".join(UNIT_HEADER) + "\n" + "\t".join(row[key] for key in UNIT_HEADER) + "\n",
                                          encoding="utf-8")

    unit(["packages/main.py"])
    return SimpleNamespace(root=root, folder=folder, selected=selected, adapter=adapter,
                           guide=guide, definition=definition, descriptor=descriptor, unit=unit)


@pytest.fixture
def project(tmp_path, monkeypatch):
    return make_project(tmp_path, monkeypatch)


class CaptureNative:
    def __init__(self):
        self.calls = []

    def run(self, role, prompt, timeout, cwd, state, active, checker, slot, config=None, settings=None):
        self.calls.append({"role": role, "settings": settings, "config": config})
        routing, body = contracts.role_contract(settings or {}, cwd, role, config)
        return {"ok": True, "routing": routing, "body": body}


def delegate(project, capture, **arguments):
    return workers.delegate({"role": "chef:dev-small", "prompt": "Implement the selected unit.", "unit": "M1", **arguments},
                            session_id="sample-owner", cwd=str(project.root), native=capture)

from tests.support import scenario


def test_hermes_task_policy_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_native_unit_selects_alias_body_references_and_preserves_routing', [{}]),
        ('test_workspace_default_does_not_inherit_legacy_logical_role_body', [{'default_role': default_role} for default_role in ['chef:dev-small', 'dev-small']]),
        ('test_requested_scope_cannot_replace_the_trusted_unit_domain', [{'arguments': arguments} for arguments in [{'files': ['notes/review.md']}, {'taskKind': 'workspace', 'files': ['notes/review.md']}, {'files': ['packages/cache/generated.py']}]]),
        ('test_native_structured_files_must_be_a_subset_of_the_approved_unit', [{'arguments': arguments} for arguments in [{'files': ['packages/other.py']}, {'files': ['packages/other.py'], 'taskKind': 'package'}]]),
        ('test_unresolved_unit_scope_cannot_be_replaced_by_explicit_task_files', [{'scope': scope} for scope in [[], 'Inspect package files', ['../outside.py'], ['packages/main.py', 4]]]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('hermes_task_policy_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    project = make_project(tmp_path, monkeypatch)
                    if case_id == 'test_native_unit_selects_alias_body_references_and_preserves_routing':
                        capture = CaptureNative()
                        result = delegate(project, capture)
                        assert result["body"] == "Use only the selected package contract."
                        assert result["routing"] == {"model": "sample-model", "provider": "sample-provider"}
                        settings = capture.calls[0]["settings"]
                        assert settings["roleContracts"] == {"dev-small": project.descriptor}
                        assert settings["readOnlySources"] == {str(project.guide): fingerprint(project.guide)}
                        assert settings["taskContract"]["allowedPaths"] == ["packages/**"]
                        assert "units.tsv" in " ".join(settings["missionSnapshot"])
                    if case_id == 'test_workspace_default_does_not_inherit_legacy_logical_role_body':
                        default_role = values['default_role']
                        project.unit(["notes/review.md"])
                        project.adapter["taskContracts"]["workspace"]["roles"]["implementSmall"] = default_role
                        write_json(project.selected, project.adapter)
                        capture = CaptureNative()
                        result = delegate(project, capture)
                        assert result["body"] == ""
                        assert capture.calls[0]["settings"]["roleContracts"] == {}
                        assert "readOnlySources" not in capture.calls[0]["settings"]
                    if case_id == 'test_requested_scope_cannot_replace_the_trusted_unit_domain':
                        arguments = values['arguments']
                        capture = CaptureNative()
                        with pytest.raises(ValueError, match="outside|fit one"):
                            delegate(project, capture, **arguments)
                        assert capture.calls == []
                    if case_id == 'test_native_structured_files_must_be_a_subset_of_the_approved_unit':
                        arguments = values['arguments']
                        capture = CaptureNative()
                        with pytest.raises(ValueError, match="outside the approved unit scope"):
                            delegate(project, capture, **arguments)
                        assert capture.calls == []
                    if case_id == 'test_unresolved_unit_scope_cannot_be_replaced_by_explicit_task_files':
                        scope = values['scope']
                        project.unit(scope)
                        capture = CaptureNative()
                        with pytest.raises(ValueError, match="approved unit with an exact file scope"):
                            delegate(project, capture, files=["packages/main.py"], taskKind="package")
                        assert capture.calls == []


def test_hermes_task_policy_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_malformed_unit_scope_is_rejected_before_native_launch', [{}]),
        ('test_structured_task_files_must_be_an_array', [{'files': files} for files in [None, 'packages/main.py']]),
        ('test_native_file_subset_is_frozen_for_typed_writes', [{}]),
        ('test_unknown_alias_is_rejected_before_native_launch', [{}]),
        ('test_task_contracts_require_a_registered_unit', [{'arguments': arguments} for arguments in [{'unit': None}, {'unit': 'missing-unit'}]]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('hermes_task_policy_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    project = make_project(tmp_path, monkeypatch)
                    if case_id == 'test_malformed_unit_scope_is_rejected_before_native_launch':
                        units = project.folder / "units.tsv"
                        units.write_text(units.read_text(encoding="utf-8").replace('["packages/main.py"]', "[invalid"), encoding="utf-8")
                        capture = CaptureNative()
                        with pytest.raises(ValueError, match="approved unit with an exact file scope"):
                            delegate(project, capture)
                        assert capture.calls == []
                    if case_id == 'test_structured_task_files_must_be_an_array':
                        files = values['files']
                        with pytest.raises(ValueError, match="must be an array"):
                            delegate(project, CaptureNative(), files=files)
                    if case_id == 'test_native_file_subset_is_frozen_for_typed_writes':
                        project.unit(["packages/main.py", "packages/other.py"])
                        capture = CaptureNative()
                        delegate(project, capture, files=["packages/main.py"])
                        settings = capture.calls[0]["settings"]
                        assert settings["taskScopeFiles"] == ["packages/main.py"]
                        active = mission.read_active(str(project.root / "state"))
                        job = native.NativeJob(str(project.root), str(project.root / "state"), active, None, None, "dev-small", settings=settings)
                        assert job.parts("packages/main.py", writable=True) == ("packages", "main.py")
                        with pytest.raises(ValueError, match="exact task assignment files"):
                            job.parts("packages/other.py", writable=True)
                        with pytest.raises(ValueError, match="exact task assignment files"):
                            job.call(native.WRITE, {"operation": "write", "path": "packages/other.py", "content": "unapproved"}, "child-task")
                        assert not (project.root / "packages/other.py").exists()
                    if case_id == 'test_unknown_alias_is_rejected_before_native_launch':
                        project.adapter["taskContracts"]["package"]["roles"]["implementSmall"] = "unregistered-builder"
                        write_json(project.selected, project.adapter)
                        capture = CaptureNative()
                        with pytest.raises(ValueError, match="role contract is unavailable"):
                            delegate(project, capture)
                        assert capture.calls == []
                    if case_id == 'test_task_contracts_require_a_registered_unit':
                        arguments = values['arguments']
                        capture = CaptureNative()
                        with pytest.raises(ValueError, match="registered unit|마일스톤"):
                            delegate(project, capture, **arguments)
                        assert capture.calls == []


def test_hermes_task_policy_3(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_unavailable_native_capability_is_reported_before_launch', [{'requirement': requirement, 'value': value} for requirement, value in [('requiredTools', 'Grep'), ('requiredCapabilities', 'query:sample')]]),
        ('test_unbound_backend_is_not_silently_substituted', [{'backend': backend} for backend in ['codex', 'claude', 'sample-attachment']]),
        ('test_changed_reference_is_rejected_before_native_launch', [{}]),
        ('test_native_job_uses_bound_settings_and_domain_write_scope', [{}]),
        ('test_task_policy_does_not_expand_native_routing_schema', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('hermes_task_policy_3', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    project = make_project(tmp_path, monkeypatch)
                    if case_id == 'test_unavailable_native_capability_is_reported_before_launch':
                        requirement = values['requirement']
                        value = values['value']
                        project.adapter["taskContracts"]["package"][requirement] = [value]
                        write_json(project.selected, project.adapter)
                        capture = CaptureNative()
                        with pytest.raises(ValueError, match="does not support required"):
                            delegate(project, capture)
                        assert capture.calls == []
                    if case_id == 'test_unbound_backend_is_not_silently_substituted':
                        backend = values['backend']
                        project.adapter["workers"]["backend"] = backend
                        if backend == "sample-attachment":
                            project.adapter["workers"]["attachments"] = {backend: {"command": [str(project.root / "sample-bridge")]}}
                        write_json(project.selected, project.adapter)
                        capture = CaptureNative()
                        with pytest.raises(ValueError, match="task contracts require the Hermes native worker backend"):
                            delegate(project, capture)
                        assert capture.calls == []
                    if case_id == 'test_changed_reference_is_rejected_before_native_launch':
                        project.guide.write_text("Changed after approval.", encoding="utf-8")
                        capture = CaptureNative()
                        with pytest.raises(ValueError, match="read-only source changed"):
                            delegate(project, capture)
                        assert capture.calls == []
                    if case_id == 'test_native_job_uses_bound_settings_and_domain_write_scope':
                        arguments = {"role": "chef:dev-small", "unit": "M1"}
                        bound = contracts.task_assignment(project.adapter, arguments, str(project.root), project.folder)
                        monkeypatch.setattr(contracts, "settings_for", lambda _: (_ for _ in ()).throw(AssertionError("must not reload settings")))
                        active = mission.read_active(str(project.root / "state"))
                        settings = bound["settings"]
                        job = native.NativeJob(str(project.root), str(project.root / "state"), active, None, None, "dev-small", settings=settings)
                        assert job.sources.read(str(project.guide))["text"] == "Selected external reference."
                        assert job.parts("packages/main.py", writable=True) == ("packages", "main.py")
                        with pytest.raises(ValueError, match="exact task assignment files"):
                            job.parts("packages/another.py", writable=True)
                        for path in ("notes/review.md", "packages/cache/generated.py"):
                            with pytest.raises(ValueError, match="outside the selected task contract"):
                                job.parts(path, writable=True)
                        settings["taskContract"]["allowedPaths"] = ["notes/**"]
                        with pytest.raises(ValueError, match="outside the selected task contract"):
                            job.parts("notes/review.md", writable=True)
                    if case_id == 'test_task_policy_does_not_expand_native_routing_schema':
                        assert {"unit", "files", "taskKind"} <= set(plugin.DELEGATE_SCHEMA["parameters"]["properties"])
                        with pytest.raises(ValueError, match="requires role"):
                            workers.delegate({"role": "chef:dev-small", "prompt": "sample", "unit": "M1", "settings": {}},
                                             session_id="sample-owner", cwd=str(project.root), native=CaptureNative())
                        with pytest.raises(ValueError, match="settings bound by chef_delegate"):
                            contracts.settings_for(str(project.root))


def test_hermes_task_policy_4(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_brief_change_during_admission_cannot_rebind_the_selected_policy', [{}]),
        ('test_status_defers_domain_selection_until_registered_unit_is_supplied', [{}]),
        ('test_child_context_exposes_bound_reference_metadata_and_the_tool_can_read_it', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('hermes_task_policy_4', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    project = make_project(tmp_path, monkeypatch)
                    if case_id == 'test_brief_change_during_admission_cannot_rebind_the_selected_policy':
                        original = workers.FileLock

                        @contextlib.contextmanager
                        def change_brief(*args, **kwargs):
                            with original(*args, **kwargs):
                                project.unit(["notes/new-brief.md"])
                                yield

                        monkeypatch.setattr(workers, "FileLock", change_brief)
                        capture = CaptureNative()
                        with pytest.raises(ValueError, match="mission brief changed"):
                            delegate(project, capture)
                        assert capture.calls == []
                    if case_id == 'test_status_defers_domain_selection_until_registered_unit_is_supplied':
                        host = SimpleNamespace(check_available=lambda: None)
                        result = workers.status(project.adapter, native=host, cwd=str(project.root))
                        assert result["available"] is True
                        assert result["taskScoped"] is True and result["taskKinds"] == ["package", "workspace"]
                        project.adapter["workers"]["backend"] = "codex"
                        result = workers.status(project.adapter, native=host, cwd=str(project.root))
                        assert result["available"] is False and "task contracts require" in result["error"]
                    if case_id == 'test_child_context_exposes_bound_reference_metadata_and_the_tool_can_read_it':
                        arguments = {"role": "chef:dev-small", "unit": "M1"}
                        settings = contracts.task_assignment(project.adapter, arguments, str(project.root), project.folder)["settings"]
                        outside = tmp_path.resolve() / "unregistered-reference.md"
                        outside.write_text("Unregistered sample.", encoding="utf-8")

                        class Lifecycle:
                            def launch(self, request):
                                self.request = request
                                host.started(parent_session_id="sample-owner", child_session_id="child-session", child_subagent_id="child",
                                             child_goal=request["goal"])
                                return {"role": "leaf", "subagent_id": "child"}

                            def wait(self, handle, timeout_seconds):
                                owner_label = "Owned mission selectors: "
                                owner = json.loads(self.request["context"].split(owner_label, 1)[1].split("\n", 1)[0])
                                assert owner == {"project": str(project.root.resolve()), "runtime": "hermes", "mission": "sample-mission"}
                                query = self.request["context"].split("Owned mission query: ", 1)[1].split("\n", 1)[0]
                                record = {"cwd": str(project.root.resolve()), "state": str(project.root / "state"),
                                          "session": "sample-owner", "mission": "sample-mission", "role": "dev-small", "guard": None}
                                assert workers.worker_denial({"cwd": str(project.root.resolve()), "han_hermes_worker": record,
                                                              "tool_name": "Bash", "tool_input": {"command": query}}) == ""
                                label = "Registered external read-only references (path/SHA-256): "
                                references = json.loads(self.request["context"].split(label, 1)[1].split("\n", 1)[0])
                                assert references == {str(project.guide): fingerprint(project.guide)}
                                assert project.guide.read_text(encoding="utf-8") not in self.request["context"]
                                selected_path = next(iter(references))
                                foreign = json.loads(host.tool(native.READ, {"operation": "read", "path": selected_path},
                                                               session_id="unassigned-session", task_id="child-task"))
                                assert "error" in foreign
                                result = json.loads(host.tool(native.READ, {"operation": "read", "path": selected_path},
                                                              session_id="child-session", task_id="child-task"))
                                assert result["text"] == "Selected external reference."
                                denied = json.loads(host.tool(native.READ, {"operation": "read", "path": str(outside)},
                                                              session_id="child-session", task_id="child-task"))
                                assert "error" in denied
                                project.guide.write_text("Changed sample reference.", encoding="utf-8")
                                changed = json.loads(host.tool(native.READ, {"operation": "read", "path": selected_path},
                                                               session_id="child-session", task_id="child-task"))
                                assert "error" in changed and "changed" in changed["error"]
                                return {"completed": True}

                            def result(self, handle):
                                return {"ready": True, "terminal_state": "SUCCEEDED", "summary": "Read selected reference."}

                            def cancel(self, handle, reason):
                                raise AssertionError("successful fake lifecycle must not be cancelled")

                        lifecycle = Lifecycle()
                        host = native.NativeWorkers(lifecycle)
                        monkeypatch.setattr(host, "check_available", lambda: None)
                        # The fake host exercises metadata and hash-bound reads only. POSIX file
                        # descriptor writes/process execution remain covered by native-only tests.
                        monkeypatch.setattr(host, "check_tool_execution", lambda: None)
                        active = mission.read_active(str(project.root / "state"))
                        result = host.run("dev-small", "Read the approved source.", 10, str(project.root), str(project.root / "state"),
                                          active, None, None, settings=settings)
                        assert result["ok"] is True and result["result"] == "Read selected reference."
