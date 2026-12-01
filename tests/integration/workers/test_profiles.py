"""Multi-account routing uses synthetic homes, identities and CLI responses."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from chef.runtimes import accounts
from chef.workers import backends, policy, profiles, routing


@pytest.fixture
def preferences(tmp_path, monkeypatch):
    source = tmp_path / "private-preferences.json"
    monkeypatch.setattr(policy.user_config, "path", lambda: source)
    monkeypatch.delenv("CHEF_WORKERS_MODE", raising=False)
    for key in (*accounts.HOME_VARIABLES.values(), *accounts.AUTH_OVERRIDES):
        monkeypatch.delenv(key, raising=False)

    def write(definitions, **options):
        source.write_text(json.dumps({"workers": {"profiles": definitions, **options}}), encoding="utf-8")

    return write


def resolve(request=None, settings=None, role="researcher"):
    return policy.resolve(request or {}, settings or {}, owner_runtime="codex", role=role)


def candidate(runtime, name, priority=100, **extra):
    return {"runtime": runtime, "profile": name, "priority": priority,
            "available": True, "roles": ["researcher"], "tools": ["Read"], **extra}


def test_registration_keeps_unconfigured_runtime_defaults(preferences):
    preferences({"primary": {"runtime": "claude", "priority": 10}})
    result = resolve()
    assert list(result["profiles"]) == ["primary", "codex-default", "grok-default"]
    assert result["profiles"]["primary"]["profileDir"] is None


@pytest.mark.parametrize("row", [None, {}, {"runtime": "unknown"}, {"runtime": "claude", "priority": True},
    {"runtime": "codex", "priority": -1}, {"runtime": "grok", "profileDir": "relative"},
    {"runtime": "claude", "profileDir": None}, {"runtime": "grok", "env": {}}])
def test_invalid_registration_is_a_configuration_error(preferences, row):
    preferences({"primary": row})
    with pytest.raises(ValueError):
        resolve()


def test_project_and_request_cannot_register_or_broaden_profile_access(preferences):
    definitions = {"primary": {"runtime": "codex"}, "secondary": {"runtime": "codex"}}
    preferences(definitions)
    with pytest.raises(ValueError, match="private user"):
        resolve(settings={"profiles": definitions})
    with pytest.raises(ValueError, match="no profiles"):
        resolve({"allowedProfiles": ["secondary"]}, {"allowedProfiles": ["primary"]})
    with pytest.raises(ValueError, match="pinned profile conflicts"):
        resolve({"profile": "secondary"}, {"allowedProfiles": ["primary"]})


def test_role_pin_and_profile_runtime_mismatch(preferences):
    preferences({"primary": {"runtime": "codex"}}, roleRouting={
        "researcher": {"runtime": "codex", "profile": "primary"}})
    assert resolve()["allowedProfiles"] == ["primary"]
    with pytest.raises(ValueError, match="conflicts with its runtime"):
        resolve(settings={"roleRouting": {"researcher": {"runtime": "claude", "profile": "primary"}}})


def test_native_mode_excludes_other_account_of_same_runtime(preferences, tmp_path):
    preferences({"primary": {"runtime": "codex"},
                 "secondary": {"runtime": "codex", "profileDir": str(tmp_path / "second")}})
    assert resolve({"mode": "native"})["allowedProfiles"] == ["primary"]


def test_priority_precedes_load_quality_and_service_rotation():
    rows = [candidate("claude", "secondary", 100), candidate("codex", "primary", 10)]
    busy = [{"status": "running", "route": rows[1]}] * 100
    for cursor in range(6):
        selected = routing.select(rows, role="researcher", jobs=busy, cursor=cursor)
        assert selected["profile"] == "primary"
    rows[1]["available"] = False
    assert routing.select(rows, role="researcher")["profile"] == "secondary"
    rows[1]["available"] = True
    assert routing.select(rows, role="researcher")["profile"] == "primary"


def test_profile_count_does_not_weight_service_rotation():
    rows = [candidate("claude", f"account-{i}") for i in range(5)]
    rows += [candidate("codex", "other"), candidate("grok", "another")]
    assert [routing.select(rows, role="researcher", cursor=i)["runtime"] for i in range(6)] == list(routing.RUNTIMES) * 2


def test_equal_priority_accounts_share_load_and_rotate():
    rows = [candidate("claude", "first"), candidate("claude", "second")]
    assert [routing.select(rows, role="researcher", cursor=i)["profile"] for i in range(2)] == ["first", "second"]
    assert routing.select(rows, role="researcher", jobs=[{"status": "running", "route": rows[0]}])["profile"] == "second"


def test_account_rotation_does_not_alias_the_service_rotation_period():
    rows = [candidate(runtime, f"{runtime}-{index}") for runtime in routing.RUNTIMES for index in range(3)]
    selected = [routing.select(rows, role="researcher", cursor=index) for index in range(9)]
    assert len({(row["runtime"], row["profile"]) for row in selected}) == 9


def test_grok_nested_account_identity_and_unauthenticated_status(preferences, tmp_path, monkeypatch):
    assert accounts.identity("grok", {}, '{"userInfo":{"userId":"sample-id"}}')
    monkeypatch.setattr(backends.shutil, "which", lambda _: "/synthetic/cli")
    def run(argv, *args, **kwargs):
        output = ('{"id":1,"result":{}}\n{"id":2,"result":{}}' if "agent" in argv
                  else '{"isAuthenticated":false}')
        return SimpleNamespace(stdout=output, stderr="", returncode=0)
    monkeypatch.setattr(backends.process, "run", run)
    with pytest.raises(ValueError, match="selected account login"):
        backends.auth("grok", str(tmp_path), {"activeProfile": accounts.binding("grok")})


def test_continuation_keeps_original_account_before_new_priority():
    rows = [candidate("claude", "primary", 10), candidate("claude", "secondary", 100)]
    selected = routing.select(rows, role="researcher", previous=rows[1])
    assert selected["profile"] == "secondary" and not selected["fresh"]
    assert routing.select(rows, role="researcher", previous=rows[1], independent=True)["profile"] == "primary"


def test_verified_account_aliases_are_not_extra_capacity():
    rows = [candidate("claude", "first", accountKey="same"), candidate("claude", "second", accountKey="same")]
    assert {routing.select(rows, role="researcher", cursor=i)["profile"] for i in range(6)} == {"first"}


@pytest.mark.parametrize("runtime", routing.RUNTIMES)
def test_concurrent_account_environments_never_mutate_parent(preferences, tmp_path, monkeypatch, runtime):
    variable = accounts.HOME_VARIABLES[runtime]
    monkeypatch.setenv(variable, str(tmp_path / "parent"))
    for key in accounts.AUTH_OVERRIDES:
        monkeypatch.setenv(key, "synthetic-override")
    before = dict(os.environ)
    rows = [accounts.binding(runtime, str(tmp_path / f"account-{i}")) for i in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        envs = list(pool.map(lambda row: backends.environment(runtime, str(tmp_path), {"activeProfile": row}), rows))
    assert [env[variable] for env in envs] == [row["profileDir"] for row in rows]
    assert all(all(key not in env for key in accounts.AUTH_OVERRIDES) for env in envs)
    assert dict(os.environ) == before


def test_default_claude_binding_preserves_unset_semantics(preferences, tmp_path):
    original = accounts.binding("claude")
    assert original["profileDir"] is None
    env = accounts.apply({"CLAUDE_CONFIG_DIR": str(tmp_path)}, original)
    assert "CLAUDE_CONFIG_DIR" not in env


@pytest.mark.parametrize("runtime", routing.RUNTIMES)
def test_auth_probe_and_actual_work_use_the_same_saved_account(preferences, tmp_path, monkeypatch, runtime):
    profile = {**accounts.binding(runtime, str(tmp_path / "account")), "priority": 10}
    Path(profile["profileDir"]).mkdir()
    if runtime == "codex":
        Path(profile["profileDir"], "auth.json").write_text(json.dumps({"tokens": {"account_id": "synthetic-account"}}))
    state = tmp_path / "state"
    state.mkdir()
    (state / "ACTIVE").write_text("{}")
    owner = {"runtime": "codex", "session": "owner", "mission": "example", "state": str(state), "files": []}
    seen = []
    monkeypatch.setattr(backends.shutil, "which", lambda _: "/synthetic/cli")

    def run(argv, text, **options):
        seen.append(options["env"][accounts.HOME_VARIABLES[runtime]])
        if "--version" in argv:
            output = "2.1.295"
        elif "auth" in argv:
            output = json.dumps({"loggedIn": True, "authMethod": "claude.ai", "email": "sample@example.invalid"})
        elif "login" in argv:
            output = "Logged in using ChatGPT"
        elif "agent" in argv:
            output = '{"id":1,"result":{}}\n{"id":2,"result":{}}'
        elif "whoami" in argv:
            output = '{"isAuthenticated":true,"userInfo":{"userId":"synthetic-account"}}'
        else:
            data = json.loads(Path(options["env"][backends.context.ENV]).read_text())
            for field in ("ready", "guardReady"):
                Path(data[field]).write_text(data["digest"])
            if runtime == "codex":
                output = '{"type":"turn.completed"}'
            else:
                output = '{"type":"result","subtype":"success","result":"observed"}'
        return SimpleNamespace(stdout=output, stderr="", returncode=0)

    monkeypatch.setattr(backends.process, "run", run)
    settings = {"activeProfile": profile}
    backends.auth(runtime, str(tmp_path), settings)
    account_key = profile["accountKey"]
    # A detached supervisor may inherit a different current default.
    monkeypatch.setenv(accounts.HOME_VARIABLES[runtime], str(tmp_path / "other"))
    response = backends.run(runtime, "researcher", "Inspect", cwd=str(tmp_path), owner=owner,
                            settings=settings, context_dir=tmp_path / "run")
    assert response["ok"] and set(seen) == {profile["profileDir"]}
    assert profile["accountKey"] == account_key


def test_changed_login_identity_is_rejected_before_work(preferences, tmp_path, monkeypatch):
    profile = {**accounts.binding("claude"), "accountKey": "previous-identity"}
    monkeypatch.setattr(backends.shutil, "which", lambda _: "/synthetic/cli")
    monkeypatch.setattr(backends.process, "run", lambda argv, *a, **k: SimpleNamespace(
        stdout="2.1.295" if "--version" in argv else '{"loggedIn":true,"authMethod":"claude.ai","accountId":"changed"}',
        stderr="", returncode=0))
    with pytest.raises(backends.AccountChanged):
        backends.auth("claude", str(tmp_path), {"activeProfile": profile})
