"""Question files stay protected from direct tool writes."""
import json

import pytest
from chef.guards import mission as mission_guard

from tests.support import isolate


@pytest.fixture
def project(tmp_path, monkeypatch):
    isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(mission_guard.execution, "registry_directory", lambda: tmp_path / "execution-registry")
    root = tmp_path / "sample-project"
    adapter = root / ".claude/orchestrator"
    adapter.mkdir(parents=True)
    (adapter / "adapter.json").write_text(json.dumps({
        "schema": 1, "paths": {"stateDir": "state"}, "guard": {"coordinatorWrite": ["state/**"]},
    }), encoding="utf-8")
    state = root / "state"
    state.mkdir()
    (state / "ACTIVE").write_text('{"id":"mission","session":"owner"}', encoding="utf-8")
    return root


def decide(project, tool, key, target, session="owner"):
    return mission_guard.decide({
        "cwd": str(project), "session_id": session, "han_runtime": "claude",
        "tool_name": tool, "tool_input": {key: target},
    })


def test_question_paths_are_denied_for_each_write_tool(project):
    tools = [("Write", "file_path"), ("Edit", "path"), ("MultiEdit", "file_path"), ("NotebookEdit", "notebook_path")]
    targets = ["state/mission/ask-1.md", "state/mission/questions/ask-1.json"]
    for tool, key in tools:
        for target in targets:
            assert decide(project, tool, key, target).deny, (tool, target)


def test_ordinary_source_read_is_allowed(project):
    result = mission_guard.decide({
        "cwd": str(project), "session_id": "owner", "han_runtime": "claude",
        "tool_name": "Read", "tool_input": {"file_path": "src/app.py"},
    })
    assert not result.deny
