"""First-install Codex registration adds missing roles and never overwrites user files."""

import json
import os
from pathlib import Path

import pytest

from chef.infrastructure import user_config
from chef.workers import backends, codex_registration, config_cli, role_settings


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(user_config, "path", lambda: tmp_path / "preferences.json")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))


def agents():
    return Path(os.environ["CODEX_HOME"]) / "agents"


def names():
    return ["chef-" + role + ".toml" for role in role_settings.ROLES]


def test_register_adds_all_roles_with_effective_settings_then_is_idempotent():
    user_config.path().write_text(json.dumps({"workers": {"codexRoles": {"dev-small": {"model": "preferred-model"}}}}),
                                  encoding="utf-8")
    result = codex_registration.register(config_cli.render)
    assert len(result["added"]) == len(names()) and not result["conflicts"] and result["reloadRequired"]
    assert "Restart" in result["instruction"]
    assert backends.read_definition("codex", agents() / "chef-dev-small.toml")["model"] == "preferred-model"
    assert not [path for path in agents().iterdir() if path.name.endswith(".tmp")]
    shown = config_cli.inspect("codex", "dev-small")["roles"]["codex"]["dev-small"]
    assert shown["nativeRegistration"] == "registered" and not shown["nativeRegistrationRequired"]
    again = codex_registration.register(config_cli.render)
    assert not again["added"] and len(again["existing"]) == len(names()) and not again["reloadRequired"]


def test_partial_registration_keeps_existing_user_file_and_reports_missing():
    agents().mkdir(parents=True)
    custom = agents() / "chef-researcher.toml"
    custom.write_text('name = "chef:researcher"\ndescription = "custom"\ndeveloper_instructions = "mine"\n', encoding="utf-8")
    shown = config_cli.inspect("codex", "dev-small")["roles"]["codex"]["dev-small"]
    assert shown["nativeRegistration"] == "missing" and shown["nativeRegistrationRequired"]
    result = codex_registration.register(config_cli.render)
    assert custom.read_text(encoding="utf-8") == 'name = "chef:researcher"\ndescription = "custom"\ndeveloper_instructions = "mine"\n'
    assert str(custom) in result["existing"] and len(result["added"]) == len(names()) - 1


def test_symlinks_and_non_files_are_conflicts_and_never_followed(tmp_path):
    agents().mkdir(parents=True)
    outside = tmp_path / "outside.toml"
    outside.write_text("keep", encoding="utf-8")
    (agents() / "chef-dev-small.toml").symlink_to(outside)
    (agents() / "chef-verifier.toml").mkdir()
    (agents() / "alternate.toml").write_text('name = "chef:researcher"')
    (agents() / "chef-dev-medium.toml").write_text('name = "wrong"')
    result = codex_registration.register(config_cli.render)
    assert {Path(row["path"]).name for row in result["conflicts"]} == {
        "chef-dev-small.toml", "chef-verifier.toml", "chef-dev-medium.toml", "chef-researcher.toml"}
    assert outside.read_text(encoding="utf-8") == "keep"
    assert len(result["added"]) == len(names()) - 4
    assert config_cli.main(["register-native", "--runtime", "codex"]) == 1


def test_agents_directory_symlink_is_rejected(tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    Path(os.environ["CODEX_HOME"]).mkdir()
    agents().symlink_to(target)
    result = codex_registration.register(config_cli.render)
    assert result["conflicts"] and not result["added"] and not list(target.iterdir())


def test_concurrent_creation_is_not_overwritten(monkeypatch):
    original = codex_registration.create_exclusive

    def racing(target, text):
        if target.name == "chef-dev-small.toml":
            target.write_text("raced", encoding="utf-8")
        original(target, text)

    monkeypatch.setattr(codex_registration, "create_exclusive", racing)
    result = codex_registration.register(config_cli.render)
    assert (agents() / "chef-dev-small.toml").read_text(encoding="utf-8") == "raced"
    assert [Path(row["path"]).name for row in result["conflicts"]] == ["chef-dev-small.toml"]


def test_sync_reports_missing_registrations_as_noop():
    result = config_cli.sync_codex()
    assert not result["updated"] and len(result["missing"]) == len(names()) and not result["reloadRequired"]
    assert "register-native" in result["instruction"]


def test_main_rejects_worker_control_read():
    from chef.workers.verification import UNIFIED, control_read

    assert not control_read(UNIFIED, ["config", "register-native", "--runtime", "codex"])
