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


def decide(project, tool, key, target, session="owner", runtime="claude"):
    return mission_guard.decide({
        "cwd": str(project), "session_id": session, "han_runtime": runtime,
        "tool_name": tool, "tool_input": {key: target},
    })


def test_question_paths_are_denied_for_each_write_tool(project):
    tools = [("Write", "file_path"), ("Edit", "path"), ("MultiEdit", "file_path"), ("NotebookEdit", "notebook_path")]
    targets = [
        "state/mission/ask-1.md",
        "state/mission/confirm-A.md",
        "state/mission/questions/ask-1.json",
        "state/mission/questions/history/ask-1/r1.json",
    ]
    for tool, key in tools:
        for target in targets:
            assert decide(project, tool, key, target).deny, (tool, target)
            path = project / target
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("old", encoding="utf-8")
            assert decide(project, tool, key, target).deny, (tool, target)


def test_structured_patch_aliases_keep_question_paths_protected(project):
    headers = ["Add File", "Update File", "Delete File", "Move to"]
    keys = ["command", "patch", "input", "patch_text"]
    for header in headers:
        for key in keys:
            patch = (
                "*** Begin Patch\n*** Update File: draft.md\n@@\n-old\n+new\n"
                f"*** {header}: state/mission/ask-1.md\n*** End Patch"
            )
            assert decide(project, "apply_patch", key, patch).deny, (header, key)
    draft = "*** Begin Patch\n*** Add File: state/mission/details/ask-1.md\n+text\n*** End Patch"
    assert not decide(project, "apply_patch", "command", draft).deny


def test_only_legacy_hermes_shell_hook_enforces_question_paths(project):
    mission = project / "state/mission"
    history = mission / "details/history/confirm-A2.md"
    history.parent.mkdir(parents=True)
    history.write_text("# generated", encoding="utf-8")
    (mission / "confirm-A2.md").write_text("current", encoding="utf-8")
    command = 'rm -rf "state/mission/details"'
    for runtime in ("claude", "codex", "grok"):
        assert mission_guard.render_output(decide(project, "Bash", "command", command, runtime=runtime)) == {}
    assert decide(project, "Bash", "command", command, runtime="hermes").deny
    notes = mission / "details/history/notes.md"
    notes.write_text("# notes", encoding="utf-8")
    (mission / "confirm-A2.md").unlink()
    assert not decide(project, "Bash", "command", 'rm -rf "state/mission/details/history/notes.md"', runtime="hermes").deny


def test_ordinary_source_read_is_allowed(project):
    result = mission_guard.decide({
        "cwd": str(project), "session_id": "owner", "han_runtime": "claude",
        "tool_name": "Read", "tool_input": {"file_path": "src/app.py"},
    })
    assert not result.deny
