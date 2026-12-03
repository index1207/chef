"""Hermes worker queries share the explicit owner and frozen reference scope."""

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from chef.guards import mission
from chef.infrastructure import user_config
from chef.runtimes.hermes import claude, native, workers
from chef.workers import verification


def fingerprint(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_workspace(tmp_path, monkeypatch):
    root = tmp_path / "sample-workspace"
    folder = root / "state/sample-mission"
    folder.mkdir(parents=True)
    (folder / "mission.md").write_text("# Sample mission\n", encoding="utf-8")
    state = root / "state"
    (state / "ACTIVE").write_text(json.dumps({"id": "sample-mission", "session": "sample-parent", "runtime": "hermes"}),
                                   encoding="utf-8")
    guide = tmp_path.resolve() / "registered-input.json"
    guide.write_text("{}", encoding="utf-8")
    other = tmp_path.resolve() / "unregistered-input.json"
    other.write_text("{}", encoding="utf-8")
    for name in ("HAN_ADAPTERS_DIR", "HAN_REPO", "CLAUDE_PROJECT_DIR", workers.WORKER_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profile"))
    monkeypatch.setenv("CHEF_WORKERS_HOME", str(tmp_path / "workers"))
    monkeypatch.setattr(user_config, "path", lambda: tmp_path / "chef-config/config.json")
    data = {"cwd": str(root.resolve()), "state": str(state.resolve()), "session": "sample-parent",
            "mission": "sample-mission", "role": "researcher", "guard": None,
            "readOnlySources": {str(guide): fingerprint(guide)}}
    return SimpleNamespace(root=root, state=state, guide=guide, other=other, data=data,
                           active=mission.read_active(str(state)), home=tmp_path / "worker-calls")


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    return make_workspace(tmp_path, monkeypatch)


def query(workspace, arguments, *, legacy=False, project=None, include_project=True):
    script = verification.LEGACY if legacy else verification.UNIFIED
    if include_project:
        selector = f'--project "{workspace.data["cwd"] if project is None else project}"'
        arguments = selector + " " + arguments if legacy else arguments + " " + selector
    return f'"{sys.executable}" "{script}" ' + arguments


def payload(workspace, command, *, data=None, inputs=None):
    return {"han_runtime": "hermes", "cwd": str(workspace.root), "han_hermes_worker": data or workspace.data,
            "tool_name": "Bash", "tool_input": {"command": command, **(inputs or {})}}

from tests.support import scenario


def test_hermes_owner_query_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_owned_mission_query_uses_the_hermes_parent_context', [{'legacy': legacy} for legacy in [False, True]]),
        ('test_query_cannot_change_owner_or_mutate_mission_state', [{'arguments': arguments} for arguments in ['mission context --runtime hermes --mission another-mission', 'mission context --runtime codex --mission sample-mission', 'mission context --runtime hermes', 'mission context --mission sample-mission', 'complete M1 --runtime hermes --mission sample-mission', 'review-scope M1 --runtime hermes --mission sample-mission']]),
        ('test_query_cannot_select_another_project_or_working_directory', [{}]),
        ('test_owner_query_requires_the_explicit_absolute_project', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('hermes_owner_query_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    workspace = make_workspace(tmp_path, monkeypatch)
                    if case_id == 'test_owned_mission_query_uses_the_hermes_parent_context':
                        legacy = values['legacy']
                        arguments = ("--runtime hermes --mission sample-mission context" if legacy
                                     else "mission context --runtime hermes --mission sample-mission")
                        assert workers.worker_denial(payload(workspace, query(workspace, arguments, legacy=legacy))) == ""
                    if case_id == 'test_query_cannot_change_owner_or_mutate_mission_state':
                        arguments = values['arguments']
                        before = workers.protected_state(str(workspace.state), workspace.active.id)
                        assert workers.worker_denial(payload(workspace, query(workspace, arguments)))
                        assert workers.protected_state(str(workspace.state), workspace.active.id) == before
                    if case_id == 'test_query_cannot_select_another_project_or_working_directory':
                        base = "mission context --runtime hermes --mission sample-mission"
                        assert workers.worker_denial(payload(workspace, query(workspace, base, project=workspace.root.parent)))
                        assert workers.worker_denial(payload(workspace, query(workspace, base), inputs={"cwd": str(workspace.root.parent)}))
                    if case_id == 'test_owner_query_requires_the_explicit_absolute_project':
                        base = "mission context --runtime hermes --mission sample-mission"
                        assert workers.worker_denial(payload(workspace, query(workspace, base, include_project=False)))
                        assert workers.worker_denial(payload(workspace, query(workspace, base, project=".")))


def test_hermes_owner_query_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_control_input_requires_the_frozen_registered_reference_and_hash', [{}]),
        ('test_current_adapter_cannot_add_reference_authority_to_a_bound_record', [{}]),
        ('test_query_permission_does_not_authorize_a_shell_tail', [{'suffix': suffix} for suffix in [' && echo extra', '; echo extra', ' > result.txt']]),
        ('test_conflicting_reference_records_fail_closed', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('hermes_owner_query_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    workspace = make_workspace(tmp_path, monkeypatch)
                    if case_id == 'test_control_input_requires_the_frozen_registered_reference_and_hash':
                        command = lambda path: query(workspace, f'question preview --input "{path}" --runtime hermes --mission sample-mission')
                        assert workers.worker_denial(payload(workspace, command(workspace.guide))) == ""
                        assert "registered" in workers.worker_denial(payload(workspace, command(workspace.other)))
                        workspace.guide.write_text('{"changed":true}', encoding="utf-8")
                        assert "changed" in workers.worker_denial(payload(workspace, command(workspace.guide)))
                    if case_id == 'test_current_adapter_cannot_add_reference_authority_to_a_bound_record':
                        adapter = workspace.root / ".hermes/orchestrator/adapter.json"
                        adapter.parent.mkdir(parents=True)
                        adapter.write_text(json.dumps({"schema": 1, "workers": {
                            "readOnlySources": {str(workspace.other): fingerprint(workspace.other)}}}), encoding="utf-8")
                        command = query(workspace, f'question preview --input "{workspace.other}" --runtime hermes --mission sample-mission')
                        assert workers.worker_denial(payload(workspace, command))
                    if case_id == 'test_query_permission_does_not_authorize_a_shell_tail':
                        suffix = values['suffix']
                        command = query(workspace, "mission context --runtime hermes --mission sample-mission")
                        assert workers.worker_denial(payload(workspace, command + suffix))
                    if case_id == 'test_conflicting_reference_records_fail_closed':
                        data = {**workspace.data, "readOperations": {"sources": {str(workspace.other): fingerprint(workspace.other)}}}
                        command = query(workspace, "mission context --runtime hermes --mission sample-mission")
                        assert "conflict" in workers.worker_denial(payload(workspace, command, data=data))


def test_hermes_owner_query_3(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_native_guard_passes_its_frozen_sources_to_the_scoped_control_reader', [{}]),
        ('test_codex_legacy_context_freezes_original_reference_authority', [{}]),
        ('test_claude_legacy_context_freezes_original_reference_authority', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('hermes_owner_query_3', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    workspace = make_workspace(tmp_path, monkeypatch)
                    if case_id == 'test_native_guard_passes_its_frozen_sources_to_the_scoped_control_reader':
                        job = native.NativeJob(str(workspace.root), str(workspace.state), workspace.active, None, None, "dev-small",
                                               settings={"readOnlySources": workspace.data["readOnlySources"]})
                        # The generic/project policies are tested separately. Exercise the actual
                        # native worker record -> shared query scope without executing a CLI.
                        monkeypatch.setattr(native.mission, "decide", lambda _: SimpleNamespace(deny="", messages=[]))
                        allowed = query(workspace, f'question preview --input "{workspace.guide}" --runtime hermes --mission sample-mission')
                        job.guard("Bash", {"command": allowed}, "native-task")
                        denied = query(workspace, f'question preview --input "{workspace.other}" --runtime hermes --mission sample-mission')
                        with pytest.raises(ValueError, match="registered"):
                            job.guard("Bash", {"command": denied}, "native-task")
                    if case_id == 'test_codex_legacy_context_freezes_original_reference_authority':
                        references = dict(workspace.data["readOnlySources"])
                        adapter = {"workers": {"readOnlySources": references}}
                        calls = []
                        monkeypatch.setattr(workers, "codex_executable", lambda: "/sample/codex")

                        def run(command, prompt, env, timeout):
                            data = json.loads(Path(env[workers.WORKER_ENV]).read_text(encoding="utf-8"))
                            calls.append(data)
                            assert data["readOnlySources"] == workspace.data["readOnlySources"]
                            references[str(workspace.other)] = fingerprint(workspace.other)
                            Path(data["ready"]).write_text(data["digest"], encoding="utf-8")
                            Path(data["guard_ready"]).write_text(data["digest"], encoding="utf-8")
                            return SimpleNamespace(returncode=0, stdout='{"type":"item.completed","item":{"type":"agent_message","text":"sample result"}}', stderr="")

                        monkeypatch.setattr(workers, "run_codex", run)
                        workspace.home.mkdir()
                        result = workers._delegate_codex(adapter, "dev-small", "Inspect the assigned files.", 10, str(workspace.root),
                                                         str(workspace.state), workspace.active, None, None, workspace.home, workspace.home)
                        assert result["ok"] and len(calls) == 2
                    if case_id == 'test_claude_legacy_context_freezes_original_reference_authority':
                        references = dict(workspace.data["readOnlySources"])
                        calls = []
                        monkeypatch.setattr(claude, "checked_executable", lambda *args, **kwargs: "/sample/claude")

                        def run(command, prompt, env, timeout, cwd):
                            data = json.loads(Path(env[workers.WORKER_ENV]).read_text(encoding="utf-8"))
                            calls.append(data)
                            assert data["readOnlySources"] == workspace.data["readOnlySources"]
                            references[str(workspace.other)] = fingerprint(workspace.other)
                            Path(data["ready"]).write_text(data["digest"], encoding="utf-8")
                            Path(data["guard_ready"]).write_text(data["digest"], encoding="utf-8")
                            return SimpleNamespace(returncode=0, stdout="", stderr="")

                        monkeypatch.setattr(claude, "run_process", run)
                        monkeypatch.setattr(claude, "parse_result", lambda result, role: {"ok": True, "result": "sample result"})
                        result = claude.run("dev-small", "Inspect the assigned files.", 10, str(workspace.root), str(workspace.state),
                                            workspace.active, None, home=workspace.home, gateway_home=workspace.home,
                                            read_only_sources=references)
                        assert result["ok"] and len(calls) == 2
