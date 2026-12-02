"""Model settings are layered data, not a second source of role instructions."""

import json
from pathlib import Path

import pytest

from chef.infrastructure import user_config
from chef.workers import backends, config_cli, role_settings


@pytest.fixture(autouse=True)
def isolated_preferences(monkeypatch, tmp_path):
    monkeypatch.setattr(user_config, "path", lambda: tmp_path / "preferences.json")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))


def save(workers):
    user_config.path().write_text(json.dumps({"workers": workers}), encoding="utf-8")


def test_no_user_file_creates_one_complete_global_configuration():
    report = config_cli.inspect()
    assert user_config.path().is_file()
    assert report["initialization"] == "created" and "defaults" not in report
    assert user_config.read()["configVersion"] == 1
    assert report["roles"]["codex"]["dev-small"]["model"] == "gpt-6-luna"
    assert report["roles"]["claude"]["verifier"]["effort"] == "low"
    assert set(report["roles"]) == set(role_settings.RUNTIMES)
    for rows in report["roles"].values():
        assert set(rows) == set(role_settings.ROLES)
        assert all(not row["nativeSyncRequired"] for row in rows.values())


def test_partial_preferences_preserve_other_fields_and_other_worker_settings():
    save({"mode": "native", "profiles": {"example": {"runtime": "codex"}},
          "codexRoles": {"dev-small": {"effort": "medium"}}})
    result = role_settings.resolve("codex", "dev-small")
    assert (result["model"], result["effort"]) == ("gpt-6-luna", "medium")
    assert result["sources"]["effort"] == str(user_config.path())
    assert user_config.read()["workers"]["mode"] == "native"


def test_project_models_and_role_definition_models_cannot_override_the_global_file():
    save({"codexRoles": {"dev-small": {"model": "personal-model", "effort": "medium"}}})
    result = role_settings.resolve("codex", "dev-small",
        definition={"model": "project-model", "effort": "high", "path": "project-role.toml"},
        project={"codexRoles": {"dev-small": {"effort": "low"}}})
    assert (result["model"], result["effort"]) == ("personal-model", "medium")
    assert result["sources"] == {"model": str(user_config.path()), "effort": str(user_config.path())}
    with pytest.raises(ValueError, match="only in"):
        role_settings.resolve("codex", "dev-small",
            request={"codexRoles": {"dev-small": {"model": "requested-model"}}})


def test_followup_stage_and_higher_base_setting_precedence():
    initial = role_settings.resolve("claude", "code-reviewer")
    followup = role_settings.resolve("claude", "code-reviewer", stage="followup")
    assert initial["model"] == "claude-opus-5-5"
    assert followup["model"] == "claude-sonnet-5-5[1m]"
    assert followup["effort"] == "high"
    save({"claudeRoles": {"code-reviewer": {"model": "preferred-model"}}})
    assert role_settings.resolve("claude", "code-reviewer", stage="followup")["model"] == "preferred-model"


@pytest.mark.parametrize("settings", [[], {"dev-small": None}, {"unknown-role": {}},
    {"dev-small": {"model": ""}}, {"dev-small": {"model": None}},
    {"dev-small": {"model": "invalid\nmodel"}}, {"dev-small": {"effort": "typo"}},
    {"dev-small": {"tools": ["Write"]}}, {"dev-small": {"stages": {"typo": {}}}},
    {"dev-small": {"stages": {"followup": {"instructions": "override"}}}}])
def test_invalid_preferences_are_rejected(settings):
    save({"codexRoles": settings})
    with pytest.raises(ValueError):
        role_settings.resolve("codex", "dev-small")


@pytest.mark.parametrize("runtime", role_settings.RUNTIMES)
def test_explicit_inherit_does_not_send_literal_inherit_to_cli(tmp_path, runtime):
    save({runtime + "Roles": {"dev-small": {"model": "inherit", "effort": "inherit"}}})
    config = backends.role_config(runtime, "dev-small")
    config["session"] = "00000000-0000-0000-0000-000000000001"
    argv = backends.command(runtime, "fictional-cli", "dev-small", config, str(tmp_path), tmp_path, {})
    assert "--model" not in argv and "--effort" not in argv and "--reasoning-effort" not in argv
    assert not any(value.startswith("model_reasoning_effort=") for value in argv)


@pytest.mark.parametrize("runtime", role_settings.RUNTIMES)
def test_incompatible_native_definition_uses_same_service_cli(monkeypatch, tmp_path, runtime):
    save({runtime + "Roles": {"dev-small": {"model": "preferred-model"}}})
    auth = []
    monkeypatch.setattr(backends, "auth", lambda name, *args: auth.append(name))
    rows = backends.candidates({}, str(tmp_path), "dev-small", native=runtime,
                               host_tools=["HostOnly"], allowed_runtimes=[runtime])
    assert len(rows) == 1 and rows[0]["available"]
    assert rows[0]["native"] is False and rows[0]["nativeSyncRequired"]
    assert rows[0]["model"] == "preferred-model" and "HostOnly" not in rows[0]["tools"]
    assert auth == [runtime]


def test_sync_changes_existing_codex_model_fields_and_preserves_instructions(tmp_path):
    directory = Path(__import__("os").environ["CODEX_HOME"]) / "agents"
    directory.mkdir(parents=True)
    target = directory / "chef-dev-small.toml"
    source = (backends.PLUGIN_ROOT / "codex/agents" / target.name).read_text(encoding="utf-8")
    target.write_text(source, encoding="utf-8")
    save({"codexRoles": {"dev-small": {"model": "preferred-model", "effort": "medium"}}})
    result = config_cli.sync_codex()
    assert result["reloadRequired"]
    assert backends.read_definition("codex", target)["instructions"] == backends.read_definition(
        "codex", backends.PLUGIN_ROOT / "codex/agents" / target.name)["instructions"]
    assert not config_cli.inspect("codex", "dev-small")["roles"]["codex"]["dev-small"]["nativeSyncRequired"]
    assert not config_cli.sync_codex()["updated"]


def test_bundled_role_headers_are_generated_from_defaults():
    from tools.generate_role_defaults import generate

    assert generate() == []


def test_existing_global_file_does_not_read_a_runtime_installations_template(monkeypatch):
    role_settings.ensure_global()
    before = user_config.path().read_bytes()
    monkeypatch.setattr(role_settings, "initial_config", lambda: pytest.fail("runtime fallback to a private template"))
    for runtime in role_settings.RUNTIMES:
        for role in role_settings.ROLES:
            result = role_settings.resolve(runtime, role)
            assert all(source.startswith(str(user_config.path())) for source in result["sources"].values())
    assert user_config.path().read_bytes() == before


def test_upgrades_preserve_chosen_values_and_unknown_preferences(monkeypatch):
    save({"mode": "native", "profiles": {"sample": {"runtime": "codex"}},
          "codexRoles": {"dev-small": {"effort": "medium"}}})
    role_settings.ensure_global()
    before = user_config.path().read_bytes()
    monkeypatch.setattr(role_settings, "initial_config", lambda: {"workers": {"codexRoles": {"dev-small": {
        "model": "different-version-model", "effort": "low"}}}})
    assert role_settings.ensure_global()["status"] == "ready"
    assert user_config.path().read_bytes() == before
    assert role_settings.resolve("codex", "dev-small")["effort"] == "medium"


def test_initialization_is_serialized_across_concurrent_runtime_starts():
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: role_settings.ensure_global(), range(8)))
    assert sum(row["status"] == "created" for row in results) == 1
    assert all(row["config"] == results[0]["config"] for row in results)


def test_incomplete_initialized_file_requires_doctor_and_preserves_values():
    role_settings.ensure_global()
    value = user_config.read()
    value["workers"]["codexRoles"]["dev-small"]["model"] = "chosen-model"
    del value["workers"]["codexRoles"]["dev-small"]["effort"]
    user_config.path().write_text(json.dumps(value), encoding="utf-8")
    before = user_config.path().read_bytes()
    with pytest.raises(ValueError, match="doctor"):
        role_settings.resolve("codex", "dev-small")
    assert user_config.path().read_bytes() == before
    assert role_settings.ensure_global(repair=True)["status"] == "completed"
    assert role_settings.resolve("codex", "dev-small")["model"] == "chosen-model"


@pytest.mark.parametrize("payload", ['not json', '{"configVersion":2,"workers":{}}',
                                    '{"workers":{"codexRoles":{"dev-small":{"effort":"typo"}}}}'])
def test_invalid_or_future_global_file_is_never_replaced(payload):
    user_config.path().write_text(payload, encoding="utf-8")
    with pytest.raises(ValueError):
        role_settings.ensure_global(repair=True)
    assert user_config.path().read_text(encoding="utf-8") == payload


def test_custom_role_definition_keeps_instructions_and_not_its_model(tmp_path):
    source = tmp_path / "custom-review.toml"
    source.write_text('model = "sample-model"\nmodel_reasoning_effort = "high"\n'
                      'developer_instructions = "Read policy.txt"\n', encoding="utf-8")
    config = backends.role_config("codex", "review", {"projectRoles": {"review": "custom-review"},
        "roleDefinitions": {"codex": {"custom-review": str(source)}}})
    assert config["model"] == "inherit"
    assert "Read policy.txt" in config["instructions"]


def test_worker_can_inspect_preferences_but_cannot_sync_native_registrations():
    from chef.workers.verification import UNIFIED, control_read

    assert control_read(UNIFIED, ["config", "show", "--runtime", "codex"])
    assert not control_read(UNIFIED, ["config", "sync-native", "--runtime", "codex"])


def test_synced_disk_file_does_not_prove_a_running_native_role_was_reloaded(monkeypatch, tmp_path):
    import os

    directory = Path(os.environ["CODEX_HOME"]) / "agents"
    directory.mkdir(parents=True)
    target = directory / "chef-dev-small.toml"
    target.write_text((backends.PLUGIN_ROOT / "codex/agents" / target.name).read_text(encoding="utf-8"), encoding="utf-8")
    save({"codexRoles": {"dev-small": {"model": "preferred-model"}}})
    config_cli.sync_codex()
    monkeypatch.setattr(backends, "auth", lambda *args: "fictional-cli")
    row = backends.candidates({}, str(tmp_path), "dev-small", native="codex", allowed_runtimes=["codex"])[0]
    assert row["native"] is False
    observed = {"model": "preferred-model", "effort": "high"}
    settings = {"observedNativeRoles": {"chef:dev-small": observed}}
    row = backends.candidates({"workers": settings}, str(tmp_path), "dev-small", native="codex",
                              host_tools=["Read"], allowed_runtimes=["codex"])[0]
    assert row.get("native", True) and row["tools"] == ["Read"]
    save({})
    row = backends.candidates({}, str(tmp_path), "dev-small", native="codex", allowed_runtimes=["codex"])[0]
    assert row["native"] is False and row["model"] == "gpt-6-luna"
