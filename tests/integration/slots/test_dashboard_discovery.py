"""Discovery shows registered missions and refuses unregistered paths."""
import json

import pytest
from chef.dashboard import discovery as dashboard_discovery
from chef.dashboard import server as dashboard
from chef.slots import commands as slots


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def adapter(state="missions", **values):
    return {"schema": 1, "project": "Example", "paths": {"stateDir": state}, **values}


def mission(root, name="example-mission", state="missions"):
    folder = root / state / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "mission.md").write_text("# example\n\n상태: 진행\n현재 단계: build\n\n## 목표\n\nGoal\n", encoding="utf-8")
    return folder


@pytest.fixture
def setup(tmp_path, monkeypatch):
    registry = tmp_path / "registry"
    registry.mkdir()
    write_json(registry / "projects.json", [])
    monkeypatch.setenv("HAN_ADAPTERS_DIR", str(registry))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    root = tmp_path / "current"
    write_json(root / ".claude/orchestrator/adapter.json", adapter())
    return root, registry


def config(root):
    located = slots.locate(str(root), "claude")
    return dashboard_discovery.Config(located, slots.read_adapter(located.adapter_path, "claude"), "claude")


def register(registry, name, roots):
    write_json(registry / name / "adapter.json", adapter())
    path = registry / "projects.json"
    entries = json.loads(path.read_text(encoding="utf-8"))
    entries.append({"adapter": name, "roots": [str(root) for root in roots]})
    write_json(path, entries)


def test_main_mission_is_collected(setup):
    root, _ = setup
    mission(root)
    found = [item for location in dashboard.collect(config(root)) for item in location.missions]
    assert found[0].id == "example-mission"


def test_unregistered_sibling_is_not_served(setup, tmp_path):
    root, registry = setup
    external = tmp_path / "registered" / "workspace"
    mission(external)
    sibling = external.parent / "sibling" / "secret.md"
    sibling.parent.mkdir()
    sibling.write_text("private", encoding="utf-8")
    register(registry, "external", [external])
    assert dashboard.route(config(root), dashboard.view_url(sibling))[0] == 403


def test_missing_root_is_visible_and_new_mission_appears_next_request(setup, tmp_path):
    root, registry = setup
    external = tmp_path / "later"
    register(registry, "missing", [tmp_path / "missing"])
    register(registry, "external", [external])
    page = dashboard.route(config(root), "/")[2].decode("utf-8")
    assert "등록 경로 없음" in page
    mission(external)
    ids = [item.id for location in dashboard.collect(config(root)) for item in location.missions]
    assert "example-mission" in ids
