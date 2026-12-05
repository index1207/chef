"""Worker CLI inspection cannot initialize or repair user-wide configuration."""

import json
from pathlib import Path

import pytest

from chef.cli import unified
from chef.infrastructure import user_config
from chef.mission.contracts import TEMPLATE_FILES, TEMPLATES_DIR
from chef.workers import context, read_operations, role_settings


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    adapter = root / ".codex/orchestrator/adapter.json"
    adapter.parent.mkdir(parents=True)
    adapter.write_text(json.dumps({"schema": 1, "paths": {"stateDir": "state"}}), encoding="utf-8")
    folder = root / "state/garden"
    folder.mkdir(parents=True)
    for name in TEMPLATE_FILES:
        (folder / name).write_bytes((Path(TEMPLATES_DIR) / name).read_bytes())
    owner = {"mission": "garden", "session": "owner", "runtime": "codex", "state": str(root / "state")}
    (root / "state/ACTIVE").write_text(json.dumps({"id": "garden", "session": "owner", "runtime": "codex"}), encoding="utf-8")
    worker = {"cwd": str(root), "phase": "work", "role": "researcher", "owner": owner,
              "readOperations": read_operations.bind({}, str(root))}
    source = tmp_path / "isolated-home/.chef/config.json"
    monkeypatch.setattr(user_config, "path", lambda: source)
    monkeypatch.setenv("HAN_ADAPTERS_DIR", str(tmp_path / "no-registry"))
    monkeypatch.setenv(context.ENV, "fixture-context")
    monkeypatch.setattr(context, "read", lambda: worker)
    return root, source


def snapshot(folder):
    if not folder.exists():
        return {}
    return {str(path.relative_to(folder)): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in folder.rglob("*") if path.is_file()}


@pytest.mark.parametrize("command", ["query", "schema", "mission-context", "context"])
def test_worker_inspection_validates_existing_config_without_global_writes(project, monkeypatch, command):
    root, source = project
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps(role_settings.initial_config()), encoding="utf-8")
    before = snapshot(source.parent.parent)
    workspace_before = snapshot(root)
    monkeypatch.setattr(role_settings, "ensure_global", lambda **_: pytest.fail("worker initialized global configuration"))
    if command == "query":
        argv = ["query", "exists", "--path", "optional.txt"]
    elif command == "context":
        argv = ["context", "--runtime", "codex", "--project", str(root), "--session", "owner"]
    else:
        argv = (["mission", "context"] if command == "mission-context" else ["schema"])
        argv.extend(["--runtime", "codex", "--project", str(root), "--mission", "garden"])
    assert unified.main(argv) == 0
    assert snapshot(source.parent.parent) == before
    assert snapshot(root) == workspace_before


def test_worker_mission_context_rejects_another_mission_without_writes(project, capsys):
    root, source = project
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps(role_settings.initial_config()), encoding="utf-8")
    home_before = snapshot(source.parent.parent)
    workspace_before = snapshot(root)
    assert unified.main(["mission", "context", "--runtime", "codex",
                         "--project", str(root), "--mission", "other"]) == 1
    assert "require explicit --mission garden" in capsys.readouterr().err
    assert snapshot(source.parent.parent) == home_before
    assert snapshot(root) == workspace_before


@pytest.mark.parametrize("state", ["missing", "incomplete", "invalid"])
@pytest.mark.parametrize("argv", [["query", "exists", "--path", "optional.txt"], ["context", "--runtime", "codex"],
                                  ["schema", "--runtime", "codex", "--mission", "garden"]])
def test_worker_missing_or_incomplete_config_requires_parent_without_creating_locks(project, monkeypatch, capsys, state, argv):
    _, source = project
    if state != "missing":
        source.parent.mkdir(parents=True)
        source.write_text('{"configVersion":1,"workers":{}}' if state == "incomplete" else "{invalid", encoding="utf-8")
    before = snapshot(source.parent.parent)
    monkeypatch.setattr(role_settings, "ensure_global", lambda **_: pytest.fail("worker attempted repair"))
    assert unified.main(argv) == 1
    assert json.loads(capsys.readouterr().out)["errorCode"] == "parent-initialization-required"
    assert snapshot(source.parent.parent) == before
    assert not source.with_suffix(".lock").exists()


def test_parent_cli_still_initializes_and_preserves_user_settings(project, monkeypatch):
    root, source = project
    monkeypatch.delenv(context.ENV)
    source.parent.mkdir(parents=True)
    source.write_text('{"workers":{"mode":"native"}}', encoding="utf-8")
    assert unified.main(["schema", "--runtime", "codex", "--project", str(root)]) == 0
    result = json.loads(source.read_text(encoding="utf-8"))
    assert result["configVersion"] == user_config.CONFIG_VERSION
    assert result["workers"]["mode"] == "native"
    role_settings.validate_config(result, complete=True)
