"""Admission fails before launch when the request or the mode is invalid."""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from chef.mission.contracts import UNIT_HEADER
from chef.workers import controller
from chef.workers.store import Store


def make_project(tmp_path, monkeypatch):
    monkeypatch.delenv("CHEF_WORKERS_MODE", raising=False)
    global_config = tmp_path / "user preferences" / "config.json"
    monkeypatch.setattr(controller.policy.user_config, "path", lambda: global_config)
    root = tmp_path / "fictional orchard"
    root.mkdir()
    (root / "source.txt").write_text("initial", encoding="utf-8")
    state = root / "state"
    folder = state / "sample-mission"
    folder.mkdir(parents=True)
    (folder / "mission.md").write_text("# Fictional mission", encoding="utf-8")
    row = dict.fromkeys(UNIT_HEADER, "sample")
    row["id"] = "U1"
    (folder / "units.tsv").write_text("\t".join(UNIT_HEADER) + "\n" + "\t".join(row[name] for name in UNIT_HEADER) + "\n", encoding="utf-8")
    adapter = {"schema": 1, "paths": {"stateDir": "state"}}
    monkeypatch.setattr(controller.configuration, "locate", lambda path, runtime: SimpleNamespace(
        project=str(root), adapter_path=str(root / "adapter.json")))
    monkeypatch.setattr(controller.configuration, "read_adapter", lambda *args: adapter)

    def request(owner="claude", role="implement"):
        (state / "ACTIVE").write_text(json.dumps({
            "id": "sample-mission", "session": "owner", "runtime": owner,
        }), encoding="utf-8")
        return {"requestId": "operation-1", "project": str(root), "ownerRuntime": owner, "ownerSession": "owner",
                "mission": "sample-mission", "unit": "U1", "role": role,
                "prompt": "Inspect the assigned fictional file.", "inputPaths": ["source.txt"],
                "files": ["source.txt"], "hostTools": ["Read", "Write"],
                "hostRoles": ["chef:" + name for name in controller.ROLE_KEYS]}

    return SimpleNamespace(root=root, state=state, request=request, store=Store(tmp_path / "worker state"),
                           adapter=adapter, global_config=global_config)


@pytest.fixture
def project(tmp_path, monkeypatch):
    return make_project(tmp_path, monkeypatch)


def choose(monkeypatch, target):
    def candidates(adapter, cwd, role, **options):
        return [{"runtime": runtime, "available": runtime == target, "roles": [role], "tools": ["Read", "Write"]}
                for runtime in controller.RUNTIMES]

    monkeypatch.setattr(controller.backends, "candidates", candidates)

from tests.support import scenario


def test_worker_admission_failure_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_invalid_mode_fails_before_any_candidate_probe', [{}]),
        ('test_file_conflict_blocks_the_same_scope_only', [{}]),
        ('test_routing_and_model_selection_use_one_global_snapshot', [{}]),
        ('test_observed_host_only_custom_role_requires_the_global_model_settings', [{'observed': observed} for observed in [None, {'model': 'claude-sonnet-5-5[1m]', 'effort': 'high'}]]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('worker_admission_failure_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    project = make_project(tmp_path, monkeypatch)
                    if case_id == 'test_invalid_mode_fails_before_any_candidate_probe':
                        cases = [("request", "off"), ("request", ""), ("request", None), ("environment", "off"), ("adapter", "native-nope")]
                        for source, invalid in cases:
                            request = project.request()
                            project.adapter.pop("workers", None)
                            monkeypatch.delenv("CHEF_WORKERS_MODE", raising=False)
                            if source == "environment":
                                monkeypatch.setenv("CHEF_WORKERS_MODE", invalid)
                            elif source == "adapter":
                                project.adapter["workers"] = {"mode": invalid}
                            else:
                                request["mode"] = invalid
                            monkeypatch.setattr(controller.backends, "candidates", lambda *args, **kwargs: pytest.fail("must not probe"))
                            with pytest.raises(ValueError, match="worker mode"):
                                controller.dispatch(request, store=project.store)
                            assert project.store.list() == []
                    if case_id == 'test_file_conflict_blocks_the_same_scope_only':
                        choose(monkeypatch, "grok")
                        first = project.request()
                        controller.dispatch(first, store=project.store, launch=lambda *args: None)
                        for difference in ({"timeout": 40}, {"attempt": 2}, {"hostTools": ["Read"]}):
                            with pytest.raises(ValueError, match="scope conflicts"):
                                controller.dispatch({**first, "requestId": "operation-2", **difference}, store=project.store, launch=lambda *args: None)
                        other = controller.dispatch({
                            **first, "requestId": "operation-3", "prompt": "Independent task", "inputPaths": [], "files": ["other.txt"],
                        }, store=project.store, launch=lambda *args: None)
                        assert other["created"] is True
                    if case_id == 'test_routing_and_model_selection_use_one_global_snapshot':
                        project.global_config.parent.mkdir(parents=True, exist_ok=True)
                        project.global_config.write_text(json.dumps({"workers": {"mode": "codex",
                            "codexRoles": {"dev-medium": {"model": "snapshot-model", "effort": "high"}}}}))
                        original = controller.policy.resolve

                        def change_after_routing(*args, **kwargs):
                            result = original(*args, **kwargs)
                            if "resolvedRoleDefinitions" not in args[0]:
                                return result
                            value = json.loads(project.global_config.read_text())
                            value["workers"]["mode"] = "claude"
                            value["workers"]["codexRoles"]["dev-medium"]["model"] = "later-model"
                            project.global_config.write_text(json.dumps(value))
                            return result

                        monkeypatch.setattr(controller.policy, "resolve", change_after_routing)
                        request, _, _ = controller.prepare(project.request())
                        assert request["allowedRuntimes"] == ["codex"]
                        assert request["resolvedRoleSettings"]["codex"]["model"] == "snapshot-model"
                    if case_id == 'test_observed_host_only_custom_role_requires_the_global_model_settings':
                        observed = values['observed']
                        project.adapter["roles"] = {"implement": "example-native-builder"}
                        monkeypatch.setattr(controller.backends, "candidates", lambda *args, **kwargs: [
                            {"runtime": runtime, "available": False, "roles": ["dev-medium"], "tools": [],
                             "error": "custom role has no foreign definition"} for runtime in controller.RUNTIMES])
                        request = {**project.request(), "hostRoles": ["example-native-builder"]}
                        if observed is None:
                            with pytest.raises(ValueError, match="no available worker"):
                                controller.dispatch(request, store=project.store)
                            continue
                        request["hostRoleSettings"] = {"example-native-builder": observed}
                        job = controller.dispatch(request, store=project.store, launch=lambda *args: pytest.fail("native work is not launched"))
                        assert job["native"] is True
                        assert job["actualRole"] == "example-native-builder"
                        assert job["route"].get("policy") == ""


def test_worker_admission_failure_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_existing_job_remains_inspectable_when_global_model_config_is_damaged', [{}]),
        ('test_foreign_owner_and_unknown_unit_are_rejected_before_probe', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('worker_admission_failure_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    project = make_project(tmp_path, monkeypatch)
                    if case_id == 'test_existing_job_remains_inspectable_when_global_model_config_is_damaged':
                        from chef.cli import unified

                        job = controller.dispatch(project.request(), store=project.store, launch=lambda *args: None)
                        project.global_config.write_text("damaged JSON", encoding="utf-8")
                        assert unified.main(["worker", "--home", str(project.store.root), "status", "--key", job["key"]]) == 0
                        captured = capsys.readouterr()
                        assert json.loads(captured.out)["key"] == job["key"]
                        assert "global config" in captured.err
                        assert project.global_config.read_text(encoding="utf-8") == "damaged JSON"
                    if case_id == 'test_foreign_owner_and_unknown_unit_are_rejected_before_probe':
                        request = project.request()
                        monkeypatch.setattr(controller.backends, "candidates", lambda *args, **kwargs: pytest.fail("not admitted"))
                        with pytest.raises(ValueError, match="ACTIVE"):
                            controller.dispatch({**request, "ownerSession": "foreign"}, store=project.store)
                        with pytest.raises(Exception, match="U2"):
                            controller.dispatch({**request, "unit": "U2"}, store=project.store)
