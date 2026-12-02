"""Admission fails before launch when the request or the mode is invalid."""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from chef.mission.contracts import UNIT_HEADER
from chef.workers import controller
from chef.workers.store import Store


@pytest.fixture
def project(tmp_path, monkeypatch):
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


def choose(monkeypatch, target):
    def candidates(adapter, cwd, role, **options):
        return [{"runtime": runtime, "available": runtime == target, "roles": [role], "tools": ["Read", "Write"]}
                for runtime in controller.RUNTIMES]

    monkeypatch.setattr(controller.backends, "candidates", candidates)


def test_invalid_mode_fails_before_any_candidate_probe(project, monkeypatch):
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


def test_file_conflict_blocks_the_same_scope_only(project, monkeypatch):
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


def test_foreign_owner_and_unknown_unit_are_rejected_before_probe(project, monkeypatch):
    request = project.request()
    monkeypatch.setattr(controller.backends, "candidates", lambda *args, **kwargs: pytest.fail("not admitted"))
    with pytest.raises(ValueError, match="ACTIVE"):
        controller.dispatch({**request, "ownerSession": "foreign"}, store=project.store)
    with pytest.raises(Exception, match="U2"):
        controller.dispatch({**request, "unit": "U2"}, store=project.store)
