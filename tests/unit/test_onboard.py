import json
from types import SimpleNamespace

from chef.cli import onboard
from chef.infrastructure import user_config


def test_first_project_and_dispatch_checks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.setenv("HAN_ADAPTERS_DIR", str(tmp_path / "absent"))
    monkeypatch.setattr(user_config, "path", lambda: tmp_path / "preferences.json")
    monkeypatch.setattr(onboard, "host_checks", lambda *args: "fixture installation")
    monkeypatch.setattr(onboard.doctor, "check_python", lambda report: report.add("OK", "python", "3.11"))
    args = SimpleNamespace(runtime="claude", role="researcher", project=None, dispatch="host", mode=None, profile=None)
    result = onboard.inspect(args)
    assert result["ok"] and not result["executionChecked"]
    args.project = str(tmp_path)
    assert not onboard.inspect(args)["ok"]
    adapter = tmp_path / ".claude/orchestrator/adapter.json"
    adapter.parent.mkdir(parents=True)
    adapter.write_text(json.dumps({"schema": 1, "project": "Example", "paths": {"vcsRoot": ".", "stateDir": "state"}}))
    args.dispatch, args.mode = "managed", "native"
    attempts = []
    def candidates(adapter, cwd, role, *, allowed_runtimes):
        attempts.append((role, allowed_runtimes))
        return [{"runtime": "claude", "available": False, "error": "login required"}]
    monkeypatch.setattr(onboard.backends, "candidates", candidates)
    result = onboard.inspect(args)
    assert attempts == [("researcher", ["claude"])] and not result["ok"]
    assert result["candidates"][0]["error"] == "login required" and not result["executionChecked"]

    observed = []
    def host(runtime, cwd, role, native_tool, *, env, local, overrides):
        observed.append((runtime, native_tool, local))
        raise ValueError("Review the worker hooks")
    monkeypatch.setattr(onboard, "host_checks", host)
    candidates = [{"runtime": name, "available": True} for name in ("codex", "grok", "claude")]
    onboard.check_worker_hooks(candidates, str(tmp_path), "chef:researcher", {})
    assert observed == [("codex", False, False), ("grok", False, False)]
    assert [row["available"] for row in candidates] == [False, False, True]


def test_headless_grok_uses_the_effective_hook_inventory(tmp_path, monkeypatch):
    root = tmp_path / "plugin"
    package = {"name": "chef", "path": str(root), "enabled": True, "trusted": True}
    hook = {"source": {"type": "plugin", "plugin_name": "chef"}, "target": str(root / "hooks/hooks.json")}
    inventory = {"plugins": [package], "projectTrusted": False, "hooks": [hook]}
    monkeypatch.setattr(onboard, "PLUGIN_ROOT", root)
    monkeypatch.setattr(onboard.shutil, "which", lambda *args, **kwargs: "grok")
    monkeypatch.setattr(onboard.native_inventory, "native_json", lambda *args, **kwargs: inventory)
    monkeypatch.setattr(onboard, "read_host_json", lambda *args: [{**package, "marketplace": "chef"}])
    assert onboard.host_checks("grok", str(tmp_path), "", False, local=False) == str(root)
