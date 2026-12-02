"""Doctor checks role routes and the shared config without dispatch."""
import hashlib
import json
import os
from pathlib import Path

import pytest
from chef.cli import doctor


@pytest.fixture(autouse=True)
def isolated_codex_home(tmp_path, monkeypatch):
    from chef.infrastructure import user_config

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setattr(user_config, "path", lambda: tmp_path / "home/.chef/config.json")


def registered_workers(runtime):
    from chef.infrastructure import user_config

    path = user_config.path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"workers": {"runtimes": [runtime],
        "profiles": {"chosen": {"runtime": runtime}}}}), encoding="utf-8")


def make_registry(tmp_path):
    adapters = tmp_path / "adapters"
    project_adapter = adapters / "t"
    project_adapter.mkdir(parents=True)
    main = tmp_path / "main"
    (main / "state").mkdir(parents=True)
    adapter = {"schema": 1, "project": "T", "paths": {"vcsRoot": ".", "stateDir": "state"},
               "guard": {"deny": [{"pattern": "^p4 submit", "reason": "no"}]}}
    (project_adapter / "adapter.json").write_text(json.dumps(adapter), encoding="utf-8")
    (project_adapter / "guard-cases.json").write_text(
        json.dumps([{"expect": "deny", "command": "p4 submit"}]), encoding="utf-8")
    (adapters / "projects.json").write_text(json.dumps([{"adapter": "t", "roots": [str(main)]}]), encoding="utf-8")
    return adapters, main


def write_role_policy(adapters, adapter_extra=None, local=None):
    path = adapters / "t" / "adapter.json"
    adapter = json.loads(path.read_text(encoding="utf-8"))
    adapter.update(adapter_extra or {})
    path.write_text(json.dumps(adapter), encoding="utf-8")
    if local is not None:
        (adapters / "t" / "local.json").write_text(json.dumps(local), encoding="utf-8")


def levels(report, area):
    return [row["level"] for row in report.rows if row["area"] == area]


def synthetic_role(tmp_path, runtime, text=None):
    path = tmp_path / ("analysis.toml" if runtime == "codex" else "analysis.md")
    if text is None:
        text = ('developer_instructions = "Read assigned inputs and report evidence."\n' if runtime == "codex"
                else '---\nmodel: inherit\neffort: high\n---\nRead assigned inputs and report evidence.\n')
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize("runtime", ["claude", "codex", "grok"])
def test_doctor_catches_missing_custom_role_even_when_guards_pass(tmp_path, runtime):
    registered_workers(runtime)
    adapters, _ = make_registry(tmp_path)
    write_role_policy(adapters, {"roles": {"research": "analysis-role"}})
    report = doctor.Report()
    doctor.check_adapter(report, "t", str(adapters / "t/adapter.json"), [], runtime)
    assert levels(report, "guard-cases") == ["OK"]
    assert levels(report, "worker-roles").count("FAIL") == 1
    assert any("analysis-role" in row["text"] and "target runtime definition" in row["text"]
               for row in report.rows if row["level"] == "FAIL")


@pytest.mark.parametrize("runtime", ["claude", "codex", "grok"])
def test_doctor_checks_effective_local_runtime_role_mapping_without_writing(tmp_path, runtime):
    adapters, _ = make_registry(tmp_path)
    path = synthetic_role(tmp_path, runtime)
    local = {"runtimes": {runtime: {"roles": {"research": "analysis-role"},
             "workers": {"roleDefinitions": {runtime: {"analysis-role": str(path)}}}}}}
    write_role_policy(adapters, local=local)
    local_path = adapters / "t/local.json"
    before = local_path.read_bytes(), path.read_bytes()
    report = doctor.Report()
    doctor.check_adapter(report, "t", str(adapters / "t/adapter.json"), [], runtime)
    assert not report.failed
    assert any("analysis-role" in row["text"] for row in report.rows if row["area"] == "worker-roles")
    assert before == (local_path.read_bytes(), path.read_bytes())


@pytest.mark.parametrize("runtime", ["claude", "codex", "grok"])
@pytest.mark.parametrize("problem", ["missing", "relative", "directory", "malformed", "empty"])
def test_doctor_rejects_unusable_role_paths_and_instructions(tmp_path, runtime, problem):
    registered_workers(runtime)
    path = synthetic_role(tmp_path, runtime)
    if problem == "missing":
        path.unlink()
    elif problem == "relative":
        path = Path("analysis.toml")
    elif problem == "directory":
        path = tmp_path
    elif problem == "malformed":
        path.write_text("invalid role definition", encoding="utf-8")
    elif problem == "empty":
        synthetic_role(tmp_path, runtime, 'developer_instructions = ""' if runtime == "codex" else '---\n---\n')
    adapter = {"roles": {"research": "analysis-role"},
               "workers": {"roleDefinitions": {runtime: {"analysis-role": str(path)}}}}
    report = doctor.Report()
    doctor.check_worker_roles(report, "sample", adapter, [], runtime)
    assert report.failed


def test_doctor_respects_explicit_review_route_and_checks_other_declared_paths(tmp_path):
    path = synthetic_role(tmp_path, "claude")
    adapter = {"roles": {"review": "auditor"}, "workers": {
        "roleRouting": {"code-reviewer": {"runtime": "claude"}},
        "roleDefinitions": {"claude": {"auditor": str(path)}}}}
    report = doctor.Report()
    doctor.check_worker_roles(report, "sample", adapter, [], "codex")
    assert not report.failed
    adapter["workers"]["roleDefinitions"]["grok"] = {"unused-alternative": str(tmp_path / "missing.md")}
    report = doctor.Report()
    doctor.check_worker_roles(report, "sample", adapter, [], "codex")
    assert not report.failed
    assert any("grok/unused-alternative" in row["text"] for row in report.rows if row["level"] == "WARN")


def test_doctor_checks_hermes_role_contract_hash_without_dispatch(tmp_path):
    path = synthetic_role(tmp_path, "codex")
    adapter = {"workers": {"roleContracts": {"researcher": {
        "path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "modelPolicy": "definition"}}}}
    report = doctor.Report()
    doctor.check_worker_roles(report, "sample", adapter, [str(tmp_path)], "hermes")
    assert not report.failed
    path.write_text('developer_instructions = "Changed evidence."', encoding="utf-8")
    report = doctor.Report()
    doctor.check_worker_roles(report, "sample", adapter, [str(tmp_path)], "hermes")
    assert report.failed


def test_doctor_creates_and_completes_only_the_shared_config(tmp_path, monkeypatch):
    from chef.infrastructure import user_config

    path = tmp_path / "preferences/config.json"
    monkeypatch.setattr(user_config, "path", lambda: path)
    report = doctor.Report()
    doctor.check_global_config(report)
    assert levels(report, "global-config") == ["OK"]
    value = json.loads(path.read_text(encoding="utf-8"))
    value["workers"]["codexRoles"]["dev-small"]["model"] = "chosen-model"
    del value["workers"]["codexRoles"]["dev-small"]["effort"]
    path.write_text(json.dumps(value), encoding="utf-8")
    report = doctor.Report()
    doctor.check_global_config(report)
    assert levels(report, "global-config") == ["OK"]
    assert "completed" in next(row["text"] for row in report.rows if row["area"] == "global-config")
    assert user_config.read()["workers"]["codexRoles"]["dev-small"] == {"model": "chosen-model", "effort": "high"}


def test_doctor_reports_invalid_config_without_resetting_it(tmp_path, monkeypatch):
    from chef.infrastructure import user_config

    path = tmp_path / "config.json"
    path.write_text("broken JSON", encoding="utf-8")
    monkeypatch.setattr(user_config, "path", lambda: path)
    report = doctor.Report()
    doctor.check_global_config(report)
    assert levels(report, "global-config") == ["FAIL"]
    assert path.read_text(encoding="utf-8") == "broken JSON"


@pytest.mark.parametrize("runtime", ["claude", "codex", "grok", "hermes"])
def test_in_tree_project_does_not_require_an_external_registry(tmp_path, monkeypatch, runtime):
    from chef.guards.adapters import adapter_relatives
    from chef.guards.contracts import USER_CONFIG_ENV

    for variable in ("HAN_ADAPTERS_DIR", "HAN_REPO", "CLAUDE_PROJECT_DIR", USER_CONFIG_ENV):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    monkeypatch.chdir(tmp_path)
    adapter = tmp_path.joinpath(*adapter_relatives(runtime)[0])
    adapter.parent.mkdir(parents=True)
    adapter.write_text(json.dumps({"schema": 1, "project": "Garden", "paths": {"stateDir": "state"}}), encoding="utf-8")
    report = doctor.Report()
    doctor.check_registry(report, runtime)
    assert not report.failed
    assert any(row["area"] == "adapter" and row["level"] == "OK" for row in report.rows)
    assert levels(report, "registry") == ["OK"]


def test_fresh_installation_needs_no_project_or_external_registry(tmp_path, monkeypatch):
    monkeypatch.delenv("HAN_ADAPTERS_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    report = doctor.Report()
    doctor.check_registry(report, "codex")
    assert not report.failed


def test_current_registered_adapter_is_not_checked_twice(tmp_path, monkeypatch):
    adapters, main = make_registry(tmp_path)
    monkeypatch.setenv("HAN_ADAPTERS_DIR", str(adapters))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(main)
    report = doctor.Report()
    doctor.check_registry(report, "codex")
    assert levels(report, "adapter") == ["OK"]


def test_current_adapter_keeps_checks_for_other_registered_roots(tmp_path, monkeypatch):
    adapters, main = make_registry(tmp_path)
    other = tmp_path / "other-project"
    (other / "state").mkdir(parents=True)
    active = other / "state/ACTIVE"
    active.write_text(json.dumps({"id": "m1", "session": "s"}), encoding="utf-8")
    os.utime(active, (1_000_000_000, 1_000_000_000))
    registry = adapters / "projects.json"
    entries = json.loads(registry.read_text())
    entries[0]["roots"].append(str(other))
    registry.write_text(json.dumps(entries), encoding="utf-8")
    monkeypatch.setenv("HAN_ADAPTERS_DIR", str(adapters))
    monkeypatch.chdir(main)
    report = doctor.Report()
    doctor.check_registry(report, "codex")
    assert levels(report, "adapter") == ["OK"]
    assert any(str(other) in row["text"] for row in report.rows if row["area"] == "active")
