import json

import os

import socket

import sys

from pathlib import Path

from types import SimpleNamespace

import pytest

from chef.cli import mission_entry as mission_entry

from chef.guards import mission as mission_guard

from chef.guards.slot_binding import write_slot_binding

from chef.infrastructure import extension_host

from tests.paths import PLUGIN_ROOT

def make_project(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    registry = tmp_path / "registry"
    registry.mkdir()
    monkeypatch.setenv("HAN_ADAPTERS_DIR", str(registry))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    script = tmp_path / "extension.py"
    script.write_text("import json,sys\nrequest=json.load(sys.stdin)\nprint(json.dumps({'schema':1,'action':'continue'}))\n", encoding="utf-8")
    adapter = root / ".claude/orchestrator/adapter.json"
    adapter.parent.mkdir(parents=True)
    adapter.write_text(json.dumps({"schema": 1, "paths": {"stateDir": ".missions"}}))
    return {"root": root, "registry": registry, "script": script, "adapter": adapter}


@pytest.fixture
def project(tmp_path, monkeypatch):
    return make_project(tmp_path, monkeypatch)

def register_extension(project, arguments=(), **extra):
    event = {"id": "sample", "roots": [str(project["root"])], "trusted": True,
             "extension": extension_host.declaration(project["script"], arguments),
             "watchFiles": [str(project["script"])], **extra}
    path = project["registry"] / "mission-entry.json"
    path.write_text(json.dumps({"schema": 1, "events": [event]}), encoding="utf-8")
    return path

@pytest.mark.parametrize("runtime", ["claude", "codex", "grok", "hermes"])
def test_extension_declaration_preserves_event_protocol_without_transition(project, runtime):
    project["script"].write_text(
        "import chef,json,sys\nrequest=json.load(sys.stdin)\n"
        "message=json.dumps({'received':request,'chef':chef.__file__,'isolated':bool(sys.flags.isolated),"
        "'args':sys.argv[1:]})\nprint(json.dumps({'schema':1,'action':'needs-input','message':message}))\n",
        encoding="utf-8")
    register_extension(project, ["literal & argument", ""])
    before = project["adapter"].read_bytes()
    selected = mission_entry.registration(str(project["root"]), runtime)
    request = {"schema": 1, "event": "beforeMission", "runtime": runtime,
               "cwd": str(project["root"]), "mode": "new", "sessionId": "session-a",
               "missionId": "sample-mission", "task": "Create a sample tool", "isSlot": False}
    result = mission_entry.execute_event(selected, request)
    message = json.loads(result["message"])
    assert message["received"] == request and message["isolated"]
    assert Path(message["chef"]).samefile(extension_host.PLUGIN_ROOT / "chef/__init__.py")
    assert message["args"] == ["literal & argument", ""]
    assert "command" not in selected["event"]
    assert project["adapter"].read_bytes() == before
    assert not (project["root"] / ".missions/ACTIVE").exists()




@pytest.mark.parametrize("input_kind", ["script", "configuration", "executable"])
def test_extension_declaration_keeps_external_inputs_outside_deployment(project, deployment_root, input_kind):
    deployed = deployment_root / "extension_input.py"
    deployed.write_text("pass\n", encoding="utf-8")
    value = extension_host.declaration(project["script"])
    if input_kind == "script":
        value["entrypoint"] = str(deployed)
    elif input_kind == "configuration":
        value["arguments"] = ["--config", str(deployed)]
    else:
        value["python"] = str(deployed)
    register_extension(project, extension=value, watchFiles=[str(project["script"]), str(deployed)])
    with pytest.raises(mission_entry.EntryError, match="outside the installed plugin"):
        mission_entry.registration(str(project["root"]), "claude")


@pytest.fixture
def deployment_root(tmp_path, monkeypatch):
    tools = mission_entry.slot_tools()
    root = tmp_path / "installed-plugin"
    root.mkdir()
    monkeypatch.setattr(mission_entry, "slot_tools", lambda: tools)
    monkeypatch.setattr(mission_entry, "DEPLOY_ROOT", str(root))
    return root

from tests.support import scenario


def test_entry_declaration_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_extension_declaration_binds_current_host_without_changing_registration', [{}]),
        ('test_extension_declaration_preserves_external_watch_contract', [{'kind': kind} for kind in ['entrypoint', 'configuration', 'relative-configuration', 'absent-watch']]),
        ('test_extension_declaration_rejects_ambiguous_or_untrusted_registration', [{'kind': kind} for kind in ['command', 'run', 'shell', 'untrusted', 'unknown-extension']]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('entry_declaration_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    project = make_project(tmp_path, monkeypatch)
                    if case_id == 'test_extension_declaration_binds_current_host_without_changing_registration':
                        registration = register_extension(project)
                        original = registration.read_bytes()
                        cores = [tmp_path / "first-core", tmp_path / "second-core"]
                        for core in cores:
                            for relative in ("extension_host.py", "chef/infrastructure/extension_host.py"):
                                target = core / relative
                                target.parent.mkdir(parents=True, exist_ok=True)
                                target.write_text("# sample official host input\n", encoding="utf-8")
                        monkeypatch.setattr(extension_host, "PLUGIN_ROOT", cores[0])
                        first = mission_entry.registration(str(project["root"]), "claude")
                        key = mission_entry.binding(str(project["root"]), "claude", "new", "session-a", "sample-mission")
                        mission_entry.write_receipt(first, key, mission_guard.Located(str(project["root"]), str(project["adapter"])),
                                                    mission_guard.NO_ACTIVE)
                        monkeypatch.setattr(extension_host, "PLUGIN_ROOT", cores[1])
                        second = mission_entry.registration(str(project["root"]), "claude")
                        assert first["fingerprint"] != second["fingerprint"]
                        assert registration.read_bytes() == original
                        with pytest.raises(mission_entry.EntryError, match="external source changed"):
                            mission_entry.guard_location({"cwd": str(project["root"]), "session_id": "session-a",
                                                          "han_runtime": "claude"}, "new", "sample-mission")
                        for relative in ("extension_host.py", "chef/infrastructure/extension_host.py"):
                            target = cores[1] / relative
                            target.write_text(target.read_text(encoding="utf-8") + "# changed\n", encoding="utf-8")
                            changed = mission_entry.registration(str(project["root"]), "claude")
                            assert changed["fingerprint"] != second["fingerprint"]
                            second = changed
                        assert not (project["root"] / ".missions/ACTIVE").exists()
                    if case_id == 'test_extension_declaration_preserves_external_watch_contract':
                        kind = values['kind']
                        config = (project["root"] if kind == "relative-configuration" else tmp_path) / "settings.json"
                        config.write_text("{}", encoding="utf-8")
                        if kind == "entrypoint":
                            register_extension(project, watchFiles=[str(config)])
                        elif kind == "absent-watch":
                            register_extension(project, watchFiles=[str(tmp_path / "missing.json")])
                        else:
                            register_extension(project, ["--config", config.name if kind == "relative-configuration" else str(config)])
                        with pytest.raises(mission_entry.EntryError, match="watchFiles|absolute"):
                            mission_entry.registration(str(project["root"]), "claude")
                    if case_id == 'test_extension_declaration_rejects_ambiguous_or_untrusted_registration':
                        kind = values['kind']
                        extra = {"command": [sys.executable, str(project["script"])]} if kind == "command" else {}
                        if kind == "run":
                            extra["run"] = "legacy command"
                        elif kind == "shell":
                            extra["shell"] = True
                        elif kind == "untrusted":
                            extra["trusted"] = False
                        elif kind == "unknown-extension":
                            extra["extension"] = {"entrypoint": str(project["script"]), "coreRoot": "unregistered"}
                        register_extension(project, **extra)
                        with pytest.raises(mission_entry.EntryError):
                            mission_entry.registration(str(project["root"]), "claude")
