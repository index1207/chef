"""Synthetic cross-runtime lifecycle checks without live services or credentials."""

import itertools
import io
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from chef.mission.contracts import UNIT_HEADER
from chef.workers import controller
from chef.workers import cli
from chef.workers.store import Store


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.delenv("CHEF_WORKERS_MODE", raising=False)
    global_config = tmp_path / "user preferences" / "config.json"
    monkeypatch.setattr(controller.policy.user_config, "path", lambda: global_config)
    project = tmp_path / "fictional orchard"
    project.mkdir()
    (project / "source.txt").write_text("initial", encoding="utf-8")
    state = project / "state"
    folder = state / "sample-mission"
    folder.mkdir(parents=True)
    (folder / "mission.md").write_text("# Fictional mission", encoding="utf-8")
    row = dict.fromkeys(UNIT_HEADER, "sample")
    row["id"] = "U1"
    (folder / "units.tsv").write_text("\t".join(UNIT_HEADER) + "\n" +
                                      "\t".join(row[name] for name in UNIT_HEADER) + "\n", encoding="utf-8")
    adapter = {"schema": 1, "paths": {"stateDir": "state"}}
    monkeypatch.setattr(controller.configuration, "locate", lambda path, runtime: SimpleNamespace(
        project=str(project), adapter_path=str(project / "adapter.json")))
    monkeypatch.setattr(controller.configuration, "read_adapter", lambda *args: adapter)

    def request(owner="claude", role="implement"):
        (state / "ACTIVE").write_text(json.dumps({"id": "sample-mission", "session": "owner",
                                                 "runtime": owner}), encoding="utf-8")
        return {"requestId": "operation-1", "project": str(project), "ownerRuntime": owner, "ownerSession": "owner",
                "mission": "sample-mission", "unit": "U1", "role": role,
                "prompt": "Inspect the assigned fictional file.", "inputPaths": ["source.txt"],
                "files": ["source.txt"], "hostTools": ["Read", "Write"],
                "hostRoles": ["chef:" + name for name in controller.ROLE_KEYS]}

    return SimpleNamespace(root=project, state=state, request=request,
                           store=Store(tmp_path / "worker state"), adapter=adapter, global_config=global_config)


def choose(monkeypatch, target):
    calls = []

    def candidates(adapter, cwd, role, **options):
        calls.append(options)
        return [{"runtime": runtime, "available": runtime == target, "roles": [role], "tools": ["Read", "Write"]}
                for runtime in controller.RUNTIMES]

    monkeypatch.setattr(controller.backends, "candidates", candidates)
    return calls


def test_model_preferences_are_frozen_for_supervised_work(project, monkeypatch):
    project.global_config.parent.mkdir(parents=True, exist_ok=True)
    project.global_config.write_text(json.dumps({"workers": {"mode": "codex",
        "codexRoles": {"dev-medium": {"model": "fictional-model", "effort": "medium"}}}}))
    monkeypatch.setattr(controller.backends, "auth", lambda *args: "fictional-cli")
    job = controller.dispatch({**project.request(), "managedExecution": True},
                              store=project.store, launch=lambda *args: None)
    assert job["route"]["model"] == "fictional-model"
    assert job["route"]["sources"]["effort"] == str(project.global_config)
    project.global_config.write_text("invalid JSON after dispatch")

    def run(runtime, role, prompt, **options):
        config = controller.backends.role_config(runtime, role, options["settings"])
        assert (config["model"], config["effort"]) == ("fictional-model", "medium")
        assert controller.backends.role_policy(config) == options["owner"]["expectedPolicy"]
        return {"ok": True}

    monkeypatch.setattr(controller.backends, "run", run)
    finished = controller.supervise(job["key"], job["token"], store=project.store)
    assert finished["status"] == "completed"


def test_invalid_model_settings_fail_before_service_probes(project, monkeypatch):
    project.global_config.parent.mkdir(parents=True, exist_ok=True)
    project.global_config.write_text('{"workers":{"codexRoles":{"dev-small":{"effort":"typo"}}}}')
    monkeypatch.setattr(controller.backends, "auth", lambda *args: pytest.fail("authentication before validation"))
    with pytest.raises(ValueError, match="effort"):
        controller.dispatch(project.request(), store=project.store, launch=lambda *args: None)


def test_routing_and_model_selection_use_one_global_snapshot(project, monkeypatch):
    project.global_config.parent.mkdir(parents=True, exist_ok=True)
    project.global_config.write_text(json.dumps({"workers": {"mode": "codex",
        "codexRoles": {"dev-medium": {"model": "snapshot-model", "effort": "high"}}}}))
    original = controller.policy.resolve

    def change_after_routing(*args, **kwargs):
        result = original(*args, **kwargs)
        if "resolvedRoleDefinitions" not in args[0]:
            return result
        value = json.loads(project.global_config.read_text())
        value["workers"]["mode"] = "claude"
        value["workers"]["codexRoles"]["dev-medium"]["model"] = "later-model"
        project.global_config.write_text(json.dumps(value))
        return result

    monkeypatch.setattr(controller.policy, "resolve", change_after_routing)
    request, _, _ = controller.prepare(project.request())
    assert request["allowedRuntimes"] == ["codex"]
    assert request["resolvedRoleSettings"]["codex"]["model"] == "snapshot-model"


def test_native_retry_preserves_the_original_model_snapshot(project, monkeypatch):
    monkeypatch.setattr(controller.backends, "auth", lambda *args: "fictional-cli")
    request = {**project.request(owner="codex"), "mode": "codex"}
    first = controller.dispatch(request, store=project.store, launch=lambda *args: None)
    project.global_config.parent.mkdir(parents=True, exist_ok=True)
    project.global_config.write_text('{"workers":{"codexRoles":{"dev-medium":{"effort":"medium"}}}}')
    retried = controller.dispatch(request, store=project.store, launch=lambda *args: None)
    assert retried["key"] == first["key"] and not retried["created"]
    assert retried["request"]["resolvedRoleSettings"]["codex"]["effort"] == "high"


def account_candidates(project, monkeypatch, runtime="claude"):
    definitions = {name: {"runtime": runtime, "priority": priority,
                          "profileDir": str(project.root.parent / name)}
                   for name, priority in (("primary", 10), ("secondary", 100))}
    project.global_config.parent.mkdir(parents=True, exist_ok=True)
    project.global_config.write_text(json.dumps({"workers": {"profiles": definitions, "runtimes": [runtime]}}))

    def candidates(adapter, cwd, role, **options):
        return [{"runtime": row["runtime"], "profile": name, "priority": row["priority"],
                 "accountKey": name, "binding": {**row, "accountKey": name}, "native": False,
                 "available": True, "roles": [role], "tools": ["Read", "Write"]}
                for name, row in adapter["workers"]["resolvedProfiles"].items()]

    monkeypatch.setattr(controller.backends, "candidates", candidates)
    return definitions


@pytest.mark.parametrize("runtime", controller.RUNTIMES)
@pytest.mark.parametrize("error_type", [controller.backends.RateLimited, controller.backends.AccountUnavailable])
def test_same_runtime_profile_fallback_preserves_account_health_and_saved_policy(project, monkeypatch, runtime, error_type):
    account_candidates(project, monkeypatch, runtime)
    job = controller.dispatch({**project.request(owner=runtime), "managedExecution": True},
                              store=project.store, launch=lambda *args: None)
    assert job["route"]["profile"] == "primary" and not job["native"]
    # Global policy changes apply only to future dispatches.
    project.global_config.write_text('{"workers":{"runtimes":["grok"]}}')
    seen = []

    def run(name, *args, **kwargs):
        row = kwargs["settings"]["activeProfile"]
        seen.append(row["accountKey"])
        if row["accountKey"] == "primary":
            raise error_type(name, {"errorCode": "rate_limited" if error_type is controller.backends.RateLimited
                                   else "account_unavailable", "error": "synthetic pre-work failure"})
        return {"ok": True}

    monkeypatch.setattr(controller.backends, "run", run)
    finished = controller.supervise(job["key"], job["token"], store=project.store)
    assert finished["status"] == "completed" and seen == ["primary", "secondary"]
    assert finished["route"]["profile"] == "secondary"
    assert len(finished["attemptHistory"]) == 1
    assert bool(project.store.health()) is (error_type is controller.backends.RateLimited)


def test_profile_pin_cannot_fallback_to_another_account(project, monkeypatch):
    account_candidates(project, monkeypatch)
    job = controller.dispatch({**project.request(), "profile": "primary", "managedExecution": True},
                              store=project.store, launch=lambda *args: None)
    def run(runtime, *args, **kwargs):
        raise controller.backends.RateLimited(runtime, {"errorCode": "rate_limited"})
    monkeypatch.setattr(controller.backends, "run", run)
    finished = controller.supervise(job["key"], job["token"], store=project.store)
    assert finished["status"] == "failed" and finished["route"]["profile"] == "primary"


def test_account_continuation_stays_on_original_profile_and_does_not_fallback(project, monkeypatch):
    account_candidates(project, monkeypatch)
    request = {**project.request(), "managedExecution": True}
    original = controller.dispatch({**request, "profile": "secondary"}, store=project.store, launch=lambda *args: None)
    project.store.finish(original["key"], original["token"], {"ok": True, "session_id": "original-session"})
    followup = controller.dispatch({**request, "requestId": "followup", "previous": original["key"]},
                                   store=project.store, launch=lambda *args: None)
    assert followup["route"]["profile"] == "secondary"
    def run(runtime, *args, **kwargs):
        assert kwargs["owner"]["resumeSession"] == "original-session"
        raise controller.backends.RateLimited(runtime, {"errorCode": "rate_limited"})
    monkeypatch.setattr(controller.backends, "run", run)
    finished = controller.supervise(followup["key"], followup["token"], store=project.store)
    assert finished["status"] == "failed" and finished["route"]["profile"] == "secondary"


def test_same_runtime_different_account_never_uses_native_host(project, monkeypatch):
    account_candidates(project, monkeypatch)
    launched = []
    job = controller.dispatch(project.request(owner="claude"), store=project.store,
                              launch=lambda *args: launched.append(args))
    assert not job["native"] and len(launched) == 1


def test_profile_continuation_accepts_priority_change_but_rejects_login_directory_change(project, monkeypatch):
    definitions = account_candidates(project, monkeypatch)
    request = {**project.request(), "managedExecution": True}
    original = controller.dispatch({**request, "profile": "secondary"}, store=project.store, launch=lambda *args: None)
    project.store.finish(original["key"], original["token"], {"ok": True, "session_id": "original-session"})
    definitions["secondary"]["priority"] = 500
    project.global_config.write_text(json.dumps({"workers": {"profiles": definitions}}))
    followup = controller.dispatch({**request, "requestId": "followup", "previous": original["key"]},
                                   store=project.store, launch=lambda *args: None)
    assert followup["route"]["profile"] == "secondary" and followup["request"]["resumeSession"] == "original-session"
    project.store.finish(followup["key"], followup["token"], {"ok": True})
    definitions["secondary"]["profileDir"] = str(project.root.parent / "changed-home")
    project.global_config.write_text(json.dumps({"workers": {"profiles": definitions}}))
    with pytest.raises(ValueError, match="original worker profile"):
        controller.dispatch({**request, "requestId": "changed", "previous": original["key"]},
                            store=project.store, launch=lambda *args: None)


def test_cli_profile_flags_restrict_and_report_account(project, monkeypatch, capsys):
    account_candidates(project, monkeypatch)
    monkeypatch.setattr(controller, "launch_supervisor", lambda *args: None)
    request = {**project.request(), "managedExecution": True}
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(json.dumps(request).encode())))
    assert cli.main(["--home", str(project.store.root), "dispatch", "--request", "-",
                     "--profile", "secondary", "--allowed-profile", "secondary"]) == 0
    response = json.loads(capsys.readouterr().out)
    assert response["route"]["profile"] == "secondary"
    assert response["allowedProfiles"] == ["secondary"]


@pytest.mark.parametrize("runtime", controller.RUNTIMES)
@pytest.mark.parametrize("changed", [False, True])
def test_native_account_result_checks_saved_login_identity(project, monkeypatch, runtime, changed):
    from chef.runtimes import accounts
    for key in accounts.AUTH_OVERRIDES:
        monkeypatch.delenv(key, raising=False)
    project.global_config.parent.mkdir(parents=True)
    project.global_config.write_text(json.dumps({"workers": {"profiles": {"primary": {"runtime": runtime}}}}))
    binding = {**accounts.binding(runtime), "priority": 100, "accountKey": "synthetic-identity"}
    monkeypatch.setattr(controller.backends, "candidates", lambda *a, **k: [{
        "runtime": runtime, "profile": "primary", "priority": 100, "accountKey": "synthetic-identity",
        "binding": binding, "native": True, "available": True, "roles": ["dev-medium"], "tools": ["Read", "Write"]}])
    def auth(*args):
        if changed:
            raise controller.backends.AccountChanged("native login changed")
        return "/synthetic/cli"
    monkeypatch.setattr(controller.backends, "auth", auth)
    job = controller.dispatch(project.request(owner=runtime), store=project.store)
    assert job["native"]
    if changed:
        with pytest.raises(ValueError, match="native login changed"):
            controller.native_result(job["key"], job["token"], {"ok": True, "evidence": ["source.txt"]}, store=project.store)
        assert project.store.get(job["key"])["status"] == "needs-inspection"
    else:
        result = controller.native_result(job["key"], job["token"], {"ok": True, "evidence": ["source.txt"]}, store=project.store)
        assert result["status"] == "completed"


@pytest.mark.parametrize("owner,target", list(itertools.product(controller.RUNTIMES, repeat=2)))
def test_all_nine_owner_target_routes_are_idempotent(project, monkeypatch, owner, target):
    calls = choose(monkeypatch, target)
    launches = []
    request = project.request(owner)
    first = controller.dispatch(request, store=project.store, launch=lambda *args: launches.append(args))
    second = controller.dispatch(request, store=project.store, launch=lambda *args: launches.append(args))
    assert first["key"] == second["key"]
    assert second["created"] is False
    assert first["native"] is (owner == target)
    assert len(launches) == (0 if owner == target else 1)
    assert calls[0] == {"native": owner, "host_tools": ["Read", "Write"],
                        "allowed_runtimes": list(controller.RUNTIMES)}


def test_native_unregistered_role_cannot_create_unusable_dispatch(project, monkeypatch):
    choose(monkeypatch, "claude")
    request = {**project.request(), "hostRoles": []}
    with pytest.raises(ValueError, match="no available worker"):
        controller.dispatch(request, store=project.store)
    assert project.store.list() == []


def test_native_worker_cli_reads_request_and_result_without_files(project, monkeypatch, capsys):
    choose(monkeypatch, "claude")
    request = project.request()
    request.pop("prompt")
    request["mode"] = "native"

    def feed(value):
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(json.dumps(value).encode())))

    args = ["--home", str(project.store.root)]
    feed(request)
    assert cli.main([*args, "dispatch", "--request", "-", "--stored-brief"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert "Approved unit U1" in result["brief"] and "goal: sample" in result["brief"]
    feed({"ok": True, "result": "Complete", "evidence": ["source.txt"]})
    assert cli.main([*args, "native-result", "--key", result["key"], "--token", result["token"], "--result", "-"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "completed"


@pytest.mark.parametrize("owner", controller.RUNTIMES)
@pytest.mark.parametrize("legacy", ["missing", "empty"])
def test_dispatch_requires_explicit_runtime_after_legacy_resume(project, monkeypatch, owner, legacy):
    calls = choose(monkeypatch, owner)
    request = project.request(owner)
    path = project.state / "ACTIVE"
    value = json.loads(path.read_text(encoding="utf-8"))
    if legacy == "missing":
        value.pop("runtime")
    else:
        value["runtime"] = ""
    path.write_text(json.dumps(value), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="mission_control.py resume"):
        controller.dispatch(request, store=project.store)
    assert calls == [] and project.store.list() == []
    assert path.read_bytes() == before


@pytest.mark.parametrize("owner,mode", list(itertools.product(controller.RUNTIMES, controller.MODES)))
def test_mode_limits_candidates_before_launch(project, monkeypatch, owner, mode):
    target = owner if mode in ("auto", "native") else mode
    calls = choose(monkeypatch, target)
    job = controller.dispatch({**project.request(owner), "mode": mode}, store=project.store,
                              launch=lambda *args: None)
    allowed = list(controller.RUNTIMES) if mode == "auto" else [target]
    assert calls[0]["allowed_runtimes"] == allowed
    assert job["route"]["runtime"] == target
    assert job["native"] is (owner == target)
    assert cli.summary(job, project.store)["mode"] == mode


@pytest.mark.parametrize("configured,environment,requested,expected", [
    (None, None, None, "auto"), ("native", None, None, "native"),
    ("native", "claude", None, "claude"), ("native", "claude", "auto", "auto"),
])
def test_mode_precedence_and_durable_pin(project, monkeypatch, configured, environment, requested, expected):
    if configured is not None:
        project.adapter["workers"] = {"mode": configured}
    if environment is not None:
        monkeypatch.setenv("CHEF_WORKERS_MODE", environment)
    request = project.request()
    if requested is not None:
        request["mode"] = requested
    prepared, adapter, owner = controller.prepare(request)
    assert prepared["mode"] == expected
    monkeypatch.setenv("CHEF_WORKERS_MODE", "grok")
    calls = choose(monkeypatch, "claude")
    controller.available_candidates(adapter, prepared, owner)
    assert calls[0]["allowed_runtimes"] == prepared["allowedRuntimes"]


@pytest.mark.parametrize("source,invalid", [(source, value)
    for source in ("request", "environment", "adapter")
    for value in ("off", "", None, 1, [], {}) if source != "environment" or isinstance(value, str)])
def test_invalid_mode_fails_before_candidates_or_admission(project, monkeypatch, source, invalid):
    request = project.request()
    if source == "environment":
        monkeypatch.setenv("CHEF_WORKERS_MODE", invalid)
    elif source == "adapter":
        project.adapter["workers"] = {"mode": invalid}
    else:
        request["mode"] = invalid
    monkeypatch.setattr(controller.backends, "candidates", lambda *a, **k: pytest.fail("must not probe"))
    with pytest.raises(ValueError, match="worker mode"):
        controller.dispatch(request, store=project.store)
    assert project.store.list() == []


def test_mode_change_cannot_reuse_submitted_request_id(project, monkeypatch):
    choose(monkeypatch, "claude")
    request = project.request()
    controller.dispatch({**request, "mode": "auto"}, store=project.store)
    with pytest.raises(ValueError, match="different intent"):
        controller.dispatch({**request, "mode": "native"}, store=project.store)


@pytest.mark.parametrize("owner", controller.RUNTIMES)
def test_global_mode_applies_across_hosts_and_is_pinned_for_existing_work(project, monkeypatch, owner):
    project.global_config.parent.mkdir()
    project.global_config.write_text('{"workers":{"mode":"native"}}', encoding="utf-8")
    choose(monkeypatch, owner)
    request = project.request(owner=owner)
    job = controller.dispatch(request, store=project.store)
    assert job["native"] and job["request"]["allowedRuntimes"] == [owner]
    project.global_config.write_text('{"workers":{"mode":"auto"}}', encoding="utf-8")
    assert controller.status(job["key"], store=project.store)["request"]["mode"] == "native"
    project.store.finish(job["key"], job["token"], {"ok": True})
    next_job = controller.dispatch({**request, "requestId": "next-work"}, store=project.store)
    assert next_job["request"]["mode"] == "auto"
    assert next_job["request"]["allowedRuntimes"] == list(controller.RUNTIMES)


@pytest.mark.parametrize("layer", ["request", "environment", "adapter"])
def test_explicit_mode_cannot_bypass_broken_global_service_boundaries(project, monkeypatch, layer):
    project.global_config.parent.mkdir()
    project.global_config.write_text("{unfinished", encoding="utf-8")
    request = project.request()
    if layer == "request":
        request["mode"] = "native"
    elif layer == "environment":
        monkeypatch.setenv("CHEF_WORKERS_MODE", "native")
    else:
        project.adapter["workers"] = {"mode": "native"}
    monkeypatch.setattr(controller.backends, "candidates", lambda *a, **k: pytest.fail("must not probe"))
    with pytest.raises(ValueError, match="global configuration"):
        controller.dispatch(request, store=project.store)
    assert project.store.list() == []


@pytest.mark.parametrize("configuration", ["{unfinished", "[]", '{"workers":[]}', '{"workers":{"mode":"off"}}'])
def test_invalid_selected_global_config_never_probes_or_admits_work(project, monkeypatch, configuration):
    project.global_config.parent.mkdir()
    project.global_config.write_text(configuration, encoding="utf-8")
    monkeypatch.setattr(controller.backends, "candidates", lambda *a, **k: pytest.fail("must not probe"))
    with pytest.raises(ValueError):
        controller.dispatch(project.request(), store=project.store)
    assert project.store.list() == []


@pytest.mark.parametrize("owner", controller.RUNTIMES)
@pytest.mark.parametrize("role", ["review", "reviewSmall", "code-reviewer", "reviewer-small", "audit"])
def test_global_review_pin_routes_native_or_external_as_needed(project, monkeypatch, owner, role):
    project.global_config.parent.mkdir()
    project.global_config.write_text(json.dumps({"workers": {
        "runtimes": ["claude", "codex"], "roleRouting": {
            "code-reviewer": {"runtime": "claude"}, "reviewer-small": {"runtime": "claude"}}}}), encoding="utf-8")
    calls = choose(monkeypatch, "claude")
    job = controller.dispatch(project.request(owner=owner, role=role), store=project.store, launch=lambda *a: None)
    assert job["route"]["runtime"] == "claude"
    assert job["native"] is (owner == "claude")
    assert calls[0]["allowed_runtimes"] == ["claude"]
    assert cli.summary(job, project.store)["allowedRuntimes"] == ["claude"]


def test_excluded_service_never_checks_authentication_even_with_explicit_auto(project, monkeypatch):
    project.global_config.parent.mkdir()
    project.global_config.write_text('{"workers":{"runtimes":["claude","codex"]}}', encoding="utf-8")
    authenticated = []
    monkeypatch.setattr(controller.backends, "auth", lambda name, *a: authenticated.append(name))
    job = controller.dispatch({**project.request(owner="grok"), "mode": "auto"},
                              store=project.store, launch=lambda *a: None)
    assert authenticated == ["claude", "codex"]
    assert job["route"]["runtime"] in ("claude", "codex")


def test_pinned_review_quota_does_not_switch_service_or_reread_global_policy(project, monkeypatch):
    project.global_config.parent.mkdir()
    project.global_config.write_text('{"workers":{"roleRouting":{"code-reviewer":{"runtime":"claude"}}}}', encoding="utf-8")
    quota_candidates(monkeypatch)
    job = controller.dispatch(project.request(owner="codex", role="review"), store=project.store, launch=lambda *a: None)
    project.global_config.write_text('{"workers":{"roleRouting":{"code-reviewer":{"runtime":"codex"}}}}', encoding="utf-8")
    calls = []

    def run(runtime, *a, **kw):
        calls.append(runtime)
        raise controller.backends.RateLimited(runtime, {"errorCode": "rate_limited", "error": "quota"})

    monkeypatch.setattr(controller.backends, "run", run)
    failed = controller.supervise(job["key"], job["token"], store=project.store)
    assert calls == ["claude"]
    assert failed["status"] == "failed" and failed["result"]["errorCode"] == "rate_limited"
    next_job = controller.dispatch({**project.request(owner="codex", role="review"), "requestId": "new-review"}, store=project.store)
    assert next_job["native"] and next_job["route"]["runtime"] == "codex"


@pytest.mark.parametrize("previous_runtime,independent,resumes", [
    ("claude", True, False), ("codex", True, False),
    ("codex", False, False), ("claude", False, True)])
def test_review_pin_respects_independence_and_previous_service_eligibility(
        project, monkeypatch, previous_runtime, independent, resumes):
    quota_candidates(monkeypatch)
    request = project.request(owner="grok", role="review")
    first = controller.dispatch({**request, "mode": previous_runtime}, store=project.store, launch=lambda *a: None)
    project.store.finish(first["key"], first["token"], {"ok": True, "session_id": "prior-context"})
    project.adapter["workers"] = {"roleRouting": {"code-reviewer": {"runtime": "claude"}}}
    followup = controller.dispatch({**request, "requestId": "followup-review", "previous": first["key"], "independent": independent},
                                   store=project.store, launch=lambda *a: None)
    assert followup["route"]["runtime"] == "claude"
    assert ("resumeSession" in followup["request"]) is resumes


def test_subset_quota_fallback_never_escapes_to_third_available_service(project, monkeypatch):
    project.adapter["workers"] = {"runtimes": ["claude", "codex"]}
    monkeypatch.setattr(controller.backends, "candidates", lambda adapter, cwd, role, **kw: [
        {"runtime": runtime, "available": True, "roles": [role], "tools": []}
        for runtime in controller.RUNTIMES])
    job = controller.dispatch(project.request(owner="grok"), store=project.store, launch=lambda *a: None)
    calls = []

    def run(runtime, *a, **kw):
        calls.append(runtime)
        raise controller.backends.RateLimited(runtime, {"errorCode": "rate_limited", "error": "quota"})

    monkeypatch.setattr(controller.backends, "run", run)
    failed = controller.supervise(job["key"], job["token"], store=project.store)
    assert calls == ["claude", "codex"]
    assert failed["status"] == "failed"


def test_same_request_id_cannot_silently_adopt_changed_role_pin(project, monkeypatch):
    project.global_config.parent.mkdir()
    project.global_config.write_text('{"workers":{"roleRouting":{"code-reviewer":{"runtime":"claude"}}}}', encoding="utf-8")
    quota_candidates(monkeypatch)
    request = project.request(role="review")
    controller.dispatch(request, store=project.store)
    project.global_config.write_text('{"workers":{"roleRouting":{"code-reviewer":{"runtime":"codex"}}}}', encoding="utf-8")
    with pytest.raises(ValueError, match="different intent"):
        controller.dispatch(request, store=project.store)


@pytest.mark.parametrize("workers", [
    {"runtimes": []}, {"roleRouting": {"review": {"runtime": "claude"}}},
    {"runtimes": ["codex"], "roleRouting": {"code-reviewer": {"runtime": "claude"}}},
    {"mode": "native", "roleRouting": {"code-reviewer": {"runtime": "codex"}}},
])
def test_policy_conflicts_fail_before_candidate_auth_or_admission(project, monkeypatch, workers):
    project.adapter["workers"] = workers
    monkeypatch.setattr(controller.backends, "candidates", lambda *a, **kw: pytest.fail("must not probe"))
    with pytest.raises(ValueError):
        controller.dispatch(project.request(), store=project.store, launch=lambda *a: pytest.fail("must not launch"))
    assert project.store.list() == []


def test_unavailable_selected_service_does_not_use_available_alternative(project, monkeypatch):
    choose(monkeypatch, "codex")
    with pytest.raises(ValueError, match="no available worker"):
        controller.dispatch({**project.request(), "mode": "claude",
                             "allowedRuntimes": list(controller.RUNTIMES)}, store=project.store,
                            launch=lambda *args: pytest.fail("must not launch"))
    assert project.store.list() == []


def test_changed_mode_overrides_previous_service_continuity(project, monkeypatch):
    quota_candidates(monkeypatch)
    request = project.request(owner="grok")
    original = controller.dispatch({**request, "mode": "claude"}, store=project.store, launch=lambda *args: None)
    project.store.finish(original["key"], original["token"], {"ok": True, "session_id": "prior-claude-session"})
    followup = controller.dispatch({**request, "requestId": "followup", "mode": "codex", "previous": original["key"]},
                                   store=project.store, launch=lambda *args: None)
    assert followup["route"]["runtime"] == "codex"
    assert "resumeSession" not in followup["request"]


def test_single_service_mode_cannot_escape_to_available_host_after_quota(project, monkeypatch):
    quota_candidates(monkeypatch)
    request = {**project.request(owner="codex"), "mode": "claude"}
    job = controller.dispatch(request, store=project.store, launch=lambda *args: None)
    calls = []

    def run(runtime, *args, **kwargs):
        calls.append(runtime)
        raise controller.backends.RateLimited(runtime, {"errorCode": "rate_limited", "error": "quota"})

    monkeypatch.setattr(controller.backends, "run", run)
    monkeypatch.setenv("CHEF_WORKERS_MODE", "auto")
    failed = controller.supervise(job["key"], job["token"], store=project.store)
    assert failed["status"] == "failed"
    assert failed["result"]["errorCode"] == "rate_limited"
    assert calls == ["claude"]


def test_cli_mode_overrides_request_without_modifying_file(project, monkeypatch, capsys):
    choose(monkeypatch, "claude")
    path = project.root / "request.json"
    path.write_text(json.dumps({**project.request(), "mode": "grok"}), encoding="utf-8")
    original = path.read_bytes()
    monkeypatch.setattr("sys.argv", ["worker.py", "--home", str(project.store.root),
                                    "dispatch", "--request", str(path), "--mode", "native"])
    assert cli.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["native"] and result["mode"] == "native"
    assert path.read_bytes() == original


def test_project_audit_role_is_preserved_for_native_spawn(project, monkeypatch):
    project.adapter["roles"] = {"review": "example-reviewer", "audit": "example-auditor"}
    observations = []

    def candidates(adapter, cwd, role, **options):
        observations.append(adapter["roles"])
        return [{"runtime": "claude", "available": True, "roles": [role], "tools": []}]

    monkeypatch.setattr(controller.backends, "candidates", candidates)
    job = controller.dispatch({**project.request(role="audit"), "hostRoles": ["example-auditor"]}, store=project.store)
    assert job["native"] is True
    assert job["actualRole"] == "example-auditor"
    assert observations[0]["review"] == "example-auditor"


@pytest.mark.parametrize("observed", [None, {"model": "claude-sonnet-5-5[1m]", "effort": "high"}])
def test_observed_host_only_custom_role_requires_the_global_model_settings(project, monkeypatch, observed):
    project.adapter["roles"] = {"implement": "example-native-builder"}
    monkeypatch.setattr(controller.backends, "candidates", lambda *a, **k: [
        {"runtime": runtime, "available": False, "roles": ["dev-medium"], "tools": [],
         "error": "custom role has no foreign definition"} for runtime in controller.RUNTIMES])
    request = {**project.request(), "hostRoles": ["example-native-builder"]}
    if observed is None:
        with pytest.raises(ValueError, match="no available worker"):
            controller.dispatch(request, store=project.store)
        return
    request["hostRoleSettings"] = {"example-native-builder": observed}
    job = controller.dispatch(request, store=project.store)
    assert job["native"] is True
    assert job["actualRole"] == "example-native-builder"
    assert job["route"].get("policy") == ""


def test_supervisor_executes_reserved_request_and_persists_result(project, monkeypatch):
    choose(monkeypatch, "grok")
    job = controller.dispatch(project.request(), store=project.store, launch=lambda *args: None)
    calls = []

    def run(runtime, role, prompt, **kwargs):
        calls.append((runtime, role, kwargs))
        assert kwargs["cancelled"]() is False
        assert Path(kwargs["owner"]["cancelPath"]).parent == controller.attempt_directory(project.store, job)
        kwargs["on_start"](os.getpid())
        return {"ok": True, "result": "Observed result", "exit_code": 0}

    monkeypatch.setattr(controller.backends, "run", run)
    result = controller.supervise(job["key"], job["token"], store=project.store)
    assert result["status"] == "completed"
    assert calls[0][0:2] == ("grok", "dev-medium")
    assert controller.status(job["key"], store=project.store)["result"]["result"] == "Observed result"
    assert len(calls) == 1


@pytest.mark.parametrize("runtime", controller.RUNTIMES)
def test_supervised_same_service_needs_no_host_role_and_cannot_use_host_only_tools(project, monkeypatch, runtime):
    calls = choose(monkeypatch, runtime)
    request = {**project.request(runtime), "mode": "native", "managedExecution": True, "hostRoles": []}
    with pytest.raises(ValueError, match="no available worker"):
        controller.dispatch({**request, "requestId": "host only", "requiredTools": ["host-only-tool"]},
                            store=project.store, launch=lambda *args: pytest.fail("host-only work was launched"))
    launches = []
    pending = controller.dispatch(request, store=project.store, launch=lambda *args: launches.append(args))
    assert not pending["native"] and pending["route"]["runtime"] == runtime
    assert len(launches) == 1 and calls[0]["native"] is None and calls[0]["allowed_runtimes"] == [runtime]


def test_supervised_verifier_requests_a_shell_for_its_bound_plan(project):
    plan = project.state / "sample-mission" / "verification.json"
    plan.write_text('{"commands":[{"argv":["check"]}]}', encoding="utf-8")
    request = {**project.request(role="verifier"), "managedExecution": True, "verificationPlan": str(plan)}
    prepared, _, _ = controller.prepare(request)
    assert prepared["requiredTools"] == ["Bash"]
    prepared, _, _ = controller.prepare({**request, "requiredTools": ["PowerShell"]})
    assert prepared["requiredTools"] == ["PowerShell"]


def test_changed_output_before_launch_never_starts_backend(project, monkeypatch):
    choose(monkeypatch, "grok")
    request = project.request()
    request["inputPaths"] = []
    job = controller.dispatch(request, store=project.store, launch=lambda *args: None)
    (project.root / "source.txt").write_text("user changed", encoding="utf-8")
    monkeypatch.setattr(controller.backends, "run", lambda *a, **k: pytest.fail("must not launch"))
    with pytest.raises(ValueError, match="output files changed"):
        controller.supervise(job["key"], job["token"], store=project.store)
    assert project.store.get(job["key"])["status"] == "needs-inspection"


def test_native_requires_existing_evidence_and_does_not_change_mission(project, monkeypatch):
    choose(monkeypatch, "claude")
    request = project.request()
    before = (project.state / "ACTIVE").read_bytes()
    job = controller.dispatch(request, store=project.store)
    with pytest.raises(ValueError, match="requires evidence"):
        controller.native_result(job["key"], job["token"], {"ok": True}, store=project.store)
    result = controller.native_result(job["key"], job["token"],
                                      {"ok": True, "evidence": ["source.txt"]}, store=project.store)
    assert result["status"] == "completed"
    assert result["result"]["evidence"]["source.txt"]
    assert (project.state / "ACTIVE").read_bytes() == before


def test_review_receipt_rejects_changed_inputs(project, monkeypatch):
    choose(monkeypatch, "claude")
    job = controller.dispatch(project.request(role="review"), store=project.store)
    (project.root / "source.txt").write_text("concurrent write", encoding="utf-8")
    with pytest.raises(ValueError, match="review inputs changed"):
        controller.native_result(job["key"], job["token"],
                                 {"ok": True, "evidence": ["source.txt"]}, store=project.store)
    assert project.store.get(job["key"])["status"] == "needs-inspection"
    assert controller.reconcile(job["key"], job["token"], ["source.txt"], store=project.store)["status"] == "failed"


def test_conflicting_file_job_is_rejected_but_other_files_can_start(project, monkeypatch):
    choose(monkeypatch, "grok")
    first = project.request()
    controller.dispatch(first, store=project.store, launch=lambda *args: None)
    with pytest.raises(ValueError, match="scope conflicts"):
        controller.dispatch({**first, "requestId": "operation-2", "prompt": "Another overlapping task"}, store=project.store,
                            launch=lambda *args: None)
    result = controller.dispatch({**first, "requestId": "operation-3", "prompt": "Independent task", "inputPaths": [], "files": ["other.txt"]},
                                  store=project.store, launch=lambda *args: None)
    assert result["created"] is True


@pytest.mark.parametrize("difference", [{"timeout": 40}, {"attempt": 2}, {"hostTools": ["Read"]}])
def test_changed_request_identity_does_not_bypass_file_conflict(project, monkeypatch, difference):
    choose(monkeypatch, "grok")
    first = project.request()
    controller.dispatch(first, store=project.store, launch=lambda *args: None)
    with pytest.raises(ValueError, match="scope conflicts"):
        controller.dispatch({**first, "requestId": "operation-2", **difference}, store=project.store, launch=lambda *args: None)


def test_dotdot_alias_and_hardlink_cannot_bypass_file_conflict(project, monkeypatch):
    choose(monkeypatch, "grok")
    (project.root / "nested").mkdir()
    first = project.request()
    controller.dispatch(first, store=project.store, launch=lambda *args: None)
    for alias in ("nested/../source.txt", "source-alias.txt"):
        if alias == "source-alias.txt":
            try:
                os.link(project.root / "source.txt", project.root / alias)
            except OSError:
                continue
        with pytest.raises(ValueError, match="scope conflicts"):
            controller.dispatch({**first, "requestId": "operation-2", "prompt": "Aliased write", "files": [alias], "inputPaths": []},
                                store=project.store, launch=lambda *args: None)


def test_owner_or_unknown_unit_rejected_before_candidate_probe(project, monkeypatch):
    request = project.request()
    monkeypatch.setattr(controller.backends, "candidates", lambda *a, **k: pytest.fail("not admitted"))
    with pytest.raises(ValueError, match="ACTIVE"):
        controller.dispatch({**request, "ownerSession": "foreign"}, store=project.store)
    with pytest.raises(Exception, match="U2"):
        controller.dispatch({**request, "unit": "U2"}, store=project.store)


def test_cancel_is_requested_until_backend_is_reaped(project, monkeypatch):
    choose(monkeypatch, "grok")
    job = controller.dispatch(project.request(), store=project.store, launch=lambda *args: None)
    result = controller.cancel(job["key"], job["token"], store=project.store)
    assert result["cancellationRequested"] is True
    assert result["status"] == "reserved"
    seen = []

    def run(*args, **kwargs):
        seen.append(kwargs["cancelled"]())
        return {"ok": False, "error": "cancelled after reaping"}

    monkeypatch.setattr(controller.backends, "run", run)
    result = controller.supervise(job["key"], job["token"], store=project.store)
    assert seen == [True]
    assert result["status"] == "cancelled"


def test_failed_partial_write_is_preserved_for_inspection(project, monkeypatch):
    choose(monkeypatch, "grok")
    job = controller.dispatch(project.request(), store=project.store, launch=lambda *args: None)

    def run(*args, **kwargs):
        (project.root / "source.txt").write_text("partial", encoding="utf-8")
        return {"ok": False, "error": "limit reached"}

    monkeypatch.setattr(controller.backends, "run", run)
    result = controller.supervise(job["key"], job["token"], store=project.store)
    assert result["status"] == "needs-inspection"
    assert (project.root / "source.txt").read_text(encoding="utf-8") == "partial"


def test_exact_resubmission_after_successful_edits_reuses_completed_job(project, monkeypatch):
    choose(monkeypatch, "grok")
    launches = []
    request = project.request()
    job = controller.dispatch(request, store=project.store, launch=lambda *args: launches.append(args))

    def run(*args, **kwargs):
        (project.root / "source.txt").write_text("implemented", encoding="utf-8")
        return {"ok": True, "result": "done"}

    monkeypatch.setattr(controller.backends, "run", run)
    controller.supervise(job["key"], job["token"], store=project.store)
    repeated = controller.dispatch(request, store=project.store, launch=lambda *args: launches.append(args))
    assert repeated["created"] is False
    assert repeated["key"] == job["key"]
    assert repeated["status"] == "completed"
    assert len(launches) == 1


def test_same_request_id_cannot_change_intent(project, monkeypatch):
    choose(monkeypatch, "grok")
    request = project.request()
    controller.dispatch(request, store=project.store, launch=lambda *args: None)
    with pytest.raises(ValueError, match="different intent"):
        controller.dispatch({**request, "prompt": "Different task"}, store=project.store, launch=lambda *args: None)


def test_correction_resumes_observed_same_policy_session(project, monkeypatch):
    choose(monkeypatch, "grok")
    request = project.request()
    prior = controller.dispatch(request, store=project.store, launch=lambda *args: None)
    project.store.finish(prior["key"], prior["token"], {"ok": True, "session_id": "observed-session"})
    correction = controller.dispatch({**request, "requestId": "correction-1", "previous": prior["key"]},
                                     store=project.store, launch=lambda *args: None)
    assert correction["route"]["runtime"] == "grok"
    assert correction["request"]["resumeSession"] == "observed-session"
    calls = []

    def run(*args, **kwargs):
        calls.append(kwargs["owner"])
        return {"ok": True}

    monkeypatch.setattr(controller.backends, "run", run)
    controller.supervise(correction["key"], correction["token"], store=project.store)
    assert calls[0]["resumeSession"] == "observed-session"


def test_independent_work_never_resumes_previous_session(project, monkeypatch):
    choose(monkeypatch, "grok")
    request = project.request(role="review")
    prior = controller.dispatch(request, store=project.store, launch=lambda *args: None)
    project.store.finish(prior["key"], prior["token"], {"ok": True, "session_id": "observed-session"})
    review = controller.dispatch({**request, "requestId": "review-2", "previous": prior["key"], "independent": True},
                                 store=project.store, launch=lambda *args: None)
    assert "resumeSession" not in review["request"]
    assert review["route"]["fresh"] is True


def test_dead_creator_without_launch_marker_is_inspection_not_a_retry(project, monkeypatch):
    choose(monkeypatch, "grok")
    launches = []
    request = project.request()
    job = controller.dispatch(request, store=project.store, launch=lambda *args: launches.append(args))
    monkeypatch.setattr(controller, "process_owner_alive", lambda record: False)
    status = controller.status(job["key"], store=project.store)
    assert status["status"] == "needs-inspection"
    again = controller.dispatch(request, store=project.store, launch=lambda *args: launches.append(args))
    assert again["key"] == job["key"]
    assert len(launches) == 1


def test_reconcile_preserves_partial_edits_and_releases_scope(project, monkeypatch):
    choose(monkeypatch, "grok")
    request = project.request()
    job = controller.dispatch(request, store=project.store, launch=lambda *args: None)
    (project.root / "source.txt").write_text("partial", encoding="utf-8")
    project.store.finish(job["key"], job["token"], {"ok": False}, status="needs-inspection")
    resolved = controller.reconcile(job["key"], job["token"], ["source.txt"], store=project.store)
    assert resolved["status"] == "failed"
    assert resolved["result"]["inspection"]["source.txt"]
    next_job = controller.dispatch({**request, "requestId": "followup"}, store=project.store, launch=lambda *args: None)
    assert next_job["created"] is True
    assert (project.root / "source.txt").read_text(encoding="utf-8") == "partial"


def test_reconcile_rejects_live_process_and_uncollected_native(project, monkeypatch):
    choose(monkeypatch, "grok")
    job = controller.dispatch(project.request(), store=project.store, launch=lambda *args: None)
    project.store.start(job["key"], job["token"], os.getpid())
    with pytest.raises(ValueError, match="still alive"):
        controller.reconcile(job["key"], job["token"], ["source.txt"], store=project.store)
    project.store.finish(job["key"], job["token"], {"ok": False})
    choose(monkeypatch, "claude")
    native = controller.dispatch({**project.request(), "requestId": "native-followup"}, store=project.store)
    with pytest.raises(ValueError, match="collect the native"):
        controller.reconcile(native["key"], native["token"], ["source.txt"], store=project.store)


def test_slow_auth_probe_does_not_hold_shared_admission(project, monkeypatch):
    slow_started = threading.Event()
    release = threading.Event()

    def candidates(adapter, cwd, role, **options):
        if "slow-helper" in options["host_tools"]:
            slow_started.set()
            assert release.wait(20)
        return [{"runtime": "grok", "available": True, "roles": [role], "tools": []}]

    monkeypatch.setattr(controller.backends, "candidates", candidates)
    base = project.request()
    slow = {**base, "requestId": "slow", "inputPaths": [], "files": ["slow.txt"], "hostTools": ["slow-helper"]}
    fast = {**base, "requestId": "fast", "inputPaths": [], "files": ["fast.txt"]}
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(controller.dispatch, slow, store=project.store, launch=lambda *args: None)
        try:
            assert slow_started.wait(10)
            second = executor.submit(controller.dispatch, fast, store=project.store, launch=lambda *args: None)
            assert second.result(timeout=8)["created"] is True
        finally:
            release.set()
        assert first.result(timeout=10)["created"] is True


def quota_candidates(monkeypatch):
    monkeypatch.setattr(controller.backends, "candidates", lambda adapter, cwd, role, **options: [
        {"runtime": runtime, "available": runtime in ("claude", "codex"), "roles": [role], "tools": []}
        for runtime in controller.RUNTIMES])


def test_probe_quota_reroutes_same_job_and_avoids_known_limited_service(project, monkeypatch):
    quota_candidates(monkeypatch)
    job = controller.dispatch(project.request(owner="grok"), store=project.store, launch=lambda *args: None)
    calls = []

    def run(runtime, *args, **kwargs):
        calls.append(runtime)
        if runtime == "claude":
            raise controller.backends.RateLimited(runtime, {"errorCode": "rate_limited", "error": "known quota response"})
        return {"ok": True, "result": "done"}

    monkeypatch.setattr(controller.backends, "run", run)
    result = controller.supervise(job["key"], job["token"], store=project.store)
    assert result["key"] == job["key"]
    assert result["status"] == "completed"
    assert result["route"]["runtime"] == "codex"
    assert calls == ["claude", "codex"]
    assert result["attemptHistory"][0]["evidence"]["errorCode"] == "rate_limited"
    followup = controller.dispatch({**project.request(owner="grok"), "requestId": "fresh-work"},
                                   store=project.store, launch=lambda *args: None)
    assert followup["route"]["runtime"] == "codex"


def test_quota_reroute_drops_other_service_resume_session(project, monkeypatch):
    quota_candidates(monkeypatch)
    request = project.request(owner="grok")
    original = controller.dispatch(request, store=project.store, launch=lambda *args: None)
    project.store.finish(original["key"], original["token"], {"ok": True, "session_id": "original-claude-session"})
    correction = controller.dispatch({**request, "requestId": "correction", "previous": original["key"]},
                                     store=project.store, launch=lambda *args: None)
    calls = []

    def run(runtime, *args, **kwargs):
        calls.append((runtime, kwargs["owner"].get("resumeSession")))
        if runtime == "claude":
            raise controller.backends.RateLimited(runtime, {"errorCode": "rate_limited", "error": "quota"})
        return {"ok": True}

    monkeypatch.setattr(controller.backends, "run", run)
    controller.supervise(correction["key"], correction["token"], store=project.store)
    assert calls == [("claude", "original-claude-session"), ("codex", None)]


def test_initial_health_selection_drops_other_service_resume_session(project, monkeypatch):
    quota_candidates(monkeypatch)
    request = project.request(owner="grok")
    original = controller.dispatch(request, store=project.store, launch=lambda *args: None)
    project.store.finish(original["key"], original["token"], {"ok": True, "session_id": "original-claude-session"})
    project.store.note_rate_limit("claude", {"errorCode": "rate_limited", "error": "observed quota"})
    correction = controller.dispatch({**request, "requestId": "correction", "previous": original["key"]},
                                     store=project.store, launch=lambda *args: None)
    assert correction["route"]["runtime"] == "codex"
    calls = []

    def run(runtime, *args, **kwargs):
        calls.append((runtime, kwargs["owner"].get("resumeSession")))
        return {"ok": True}

    monkeypatch.setattr(controller.backends, "run", run)
    controller.supervise(correction["key"], correction["token"], store=project.store)
    assert calls == [("codex", None)]


def test_quota_fallback_to_owner_is_native_handoff_not_completion(project, monkeypatch):
    quota_candidates(monkeypatch)
    job = controller.dispatch(project.request(owner="codex"), store=project.store, launch=lambda *args: None)
    calls = []

    def run(runtime, *args, **kwargs):
        calls.append(runtime)
        raise controller.backends.RateLimited(runtime, {"errorCode": "rate_limited", "error": "quota"})

    monkeypatch.setattr(controller.backends, "run", run)
    handoff = controller.supervise(job["key"], job["token"], store=project.store)
    assert calls == ["claude"]
    assert handoff["status"] == "reserved"
    assert handoff["native"] is True
    assert controller.wait(job["key"], seconds=1, store=project.store)["native"] is True


def test_all_probe_quota_failures_are_retained_without_repeat_attempt(project, monkeypatch):
    quota_candidates(monkeypatch)
    job = controller.dispatch(project.request(owner="grok"), store=project.store, launch=lambda *args: None)
    calls = []

    def run(runtime, *args, **kwargs):
        calls.append(runtime)
        raise controller.backends.RateLimited(runtime, {"errorCode": "rate_limited", "error": "quota"})

    monkeypatch.setattr(controller.backends, "run", run)
    result = controller.supervise(job["key"], job["token"], store=project.store)
    assert calls == ["claude", "codex"]
    assert result["status"] == "failed"
    assert result["result"]["errorCode"] == "rate_limited"
    assert len(result["attemptHistory"]) == 2


def test_probe_quota_does_not_reroute_after_partial_changes(project, monkeypatch):
    quota_candidates(monkeypatch)
    job = controller.dispatch(project.request(owner="grok"), store=project.store, launch=lambda *args: None)
    calls = []

    def run(runtime, *args, **kwargs):
        calls.append(runtime)
        (project.root / "source.txt").write_text("unexpected partial edit", encoding="utf-8")
        raise controller.backends.RateLimited(runtime, {"errorCode": "rate_limited", "error": "quota"})

    monkeypatch.setattr(controller.backends, "run", run)
    with pytest.raises(ValueError, match="cannot safely reroute"):
        controller.supervise(job["key"], job["token"], store=project.store)
    assert calls == ["claude"]
    assert project.store.get(job["key"])["status"] == "needs-inspection"


def test_work_phase_quota_updates_health_and_preserves_partial_scope(project, monkeypatch):
    quota_candidates(monkeypatch)
    request = project.request(owner="grok")
    job = controller.dispatch(request, store=project.store, launch=lambda *args: None)
    calls = []

    def run(runtime, *args, **kwargs):
        calls.append(runtime)
        (project.root / "source.txt").write_text("partial implementation", encoding="utf-8")
        return {"ok": False, "errorCode": "rate_limited", "error": "quota reached during work"}

    monkeypatch.setattr(controller.backends, "run", run)
    failed = controller.supervise(job["key"], job["token"], store=project.store)
    assert calls == ["claude"]
    assert failed["status"] == "needs-inspection"
    assert failed["result"]["errorCode"] == "rate_limited"
    assert (project.root / "source.txt").read_text(encoding="utf-8") == "partial implementation"
    choose(monkeypatch, "codex")
    controller.dispatch({**request, "requestId": "holding-codex", "files": ["holding.txt"], "inputPaths": []},
                        store=project.store, launch=lambda *args: None)
    quota_candidates(monkeypatch)
    next_job = controller.dispatch({**request, "requestId": "independent-work", "files": ["next.txt"], "inputPaths": []},
                                   store=project.store, launch=lambda *args: None)
    assert next_job["route"]["runtime"] == "codex"
    with pytest.raises(ValueError, match="scope conflicts"):
        controller.dispatch({**request, "requestId": "overlapping-work"}, store=project.store, launch=lambda *args: None)


def test_cli_summary_bounds_results_and_omits_full_pending_request(project, monkeypatch):
    choose(monkeypatch, "grok")
    job = controller.dispatch(project.request(), store=project.store, launch=lambda *args: None)
    pending = cli.summary(job, project.store)
    assert "request" not in pending
    assert "brief" not in pending
    completed = project.store.finish(job["key"], job["token"], {"ok": True, "result": "x" * 10000})
    result = cli.summary(completed, project.store)
    assert len(result["result"]["result"]) == 2000
    assert result["result"]["truncated"] is True
    assert json.loads(Path(result["details"]).read_text(encoding="utf-8"))["result"] == "x" * 10000


def test_recover_owner_validates_current_active_without_relaunch(project, monkeypatch):
    choose(monkeypatch, "claude")
    job = controller.dispatch(project.request(), store=project.store)
    with pytest.raises(ValueError, match="ACTIVE"):
        controller.recover_owner(job["key"], job["token"], "codex", "new-owner", store=project.store)
    (project.state / "ACTIVE").write_text(json.dumps({"id": "sample-mission", "session": "new-owner",
                                                     "runtime": "codex"}), encoding="utf-8")
    result = controller.recover_owner(job["key"], job["token"], "codex", "new-owner", store=project.store)
    assert result["status"] == "reserved"
    assert result["request"]["ownerSession"] == "new-owner"


@pytest.mark.parametrize("field,value", [("project", "relative"), ("timeout", True), ("files", ["../escape"]),
                                        ("requiredTools", "Bash"), ("files", [".git/config"])])
def test_invalid_requests_cannot_reserve_jobs(project, field, value):
    with pytest.raises((ValueError, OSError)):
        controller.prepare({**project.request(), field: value})
    assert project.store.list() == []


@pytest.mark.parametrize("runtime", controller.RUNTIMES)
@pytest.mark.parametrize("ok", [True, False])
@pytest.mark.parametrize("legacy_inline", [True, False])
def test_old_native_directory_output_can_be_collected_and_inspected(project, monkeypatch, runtime, ok, legacy_inline):
    choose(monkeypatch, runtime)
    request = project.request(owner=runtime)
    request["files"].append("artifacts")
    with monkeypatch.context() as old_installation:
        old_installation.setattr(controller, "implementation_digest", lambda: "retired-implementation")
        job = controller.dispatch(request, store=project.store)
    saved = project.store.get(job["key"])
    assert saved["request"]["beforeFiles"]["artifacts"] is None
    if legacy_inline:
        state = json.loads(project.store.path.read_text(encoding="utf-8"))
        state["jobs"][job["key"]] = saved
        project.store.path.write_text(json.dumps(state), encoding="utf-8")
    artifacts = project.root / "artifacts"
    artifacts.mkdir()
    (artifacts / "leaf.txt").write_text("synthetic output", encoding="utf-8")
    controller.cancel(job["key"], job["token"], store=project.store)
    with pytest.raises(ValueError, match="collect the native"):
        controller.reconcile(job["key"], job["token"], ["source.txt"], store=project.store)
    receipt = {"ok": ok, "result": "host collected the stopped agent", "evidence": ["source.txt"]}
    if not ok:
        receipt.update(error="synthetic worker failure", errorCode="worker_failure")
    result = controller.native_result(job["key"], job["token"], receipt, store=project.store)
    assert result["status"] == "needs-inspection"
    assert result["result"]["ok"] is False
    assert result["result"]["errorCode"] == "path_snapshot_failed"
    if not ok:
        assert result["result"]["workerError"] == receipt["error"]
        assert result["result"]["workerErrorCode"] == receipt["errorCode"]
    assert result["result"]["files"]["artifacts"] == {
        "kind": "invalid-path", "error": "snapshot accepts exact files only"}
    marker = controller.attempt_directory(project.store, job) / "native-collected.json"
    assert json.loads(marker.read_text(encoding="utf-8"))["files"] == result["result"]["files"]
    followup = {**request, "requestId": "followup", "files": ["artifacts/leaf.txt"], "inputPaths": []}
    prepared, _, _ = controller.prepare(followup)
    with pytest.raises(ValueError, match="scope conflicts"):
        controller.check_conflicts(project.store, prepared)
    inspected = controller.reconcile(job["key"], job["token"], ["source.txt"], store=project.store)
    assert inspected["status"] == "failed"
    assert inspected["result"]["previousResult"] == result["result"]
    assert inspected["result"]["files"] == result["result"]["files"]
    assert inspected["request"] == saved["request"]
    assert (artifacts / "leaf.txt").read_text(encoding="utf-8") == "synthetic output"
    controller.check_conflicts(project.store, prepared)


@pytest.mark.parametrize("field", ["files"])
def test_existing_directories_still_cannot_be_admitted(project, field):
    (project.root / "artifacts").mkdir()
    with pytest.raises(ValueError, match="exact files only"):
        controller.prepare({**project.request(), field: ["artifacts"]})
    assert project.store.list() == []


def test_default_worker_timeout_fits_the_unit_without_rejecting_an_implicit_default(project, monkeypatch):
    ownership = controller.ownership

    def owned(request):
        adapter, owner = ownership(request)
        return adapter, {**owner, "timeboxSeconds": 60}

    monkeypatch.setattr(controller, "ownership", owned)
    prepared, _, _ = controller.prepare(project.request())
    assert prepared["timeout"] == 60
    with pytest.raises(ValueError, match="unit timebox"):
        controller.prepare({**project.request(), "timeout": 61})


def test_read_directory_scope_and_per_request_role_do_not_change_the_adapter(project):
    (project.root / "inputs").mkdir()
    (project.root / "inputs/reference.txt").write_text("reference", encoding="utf-8")
    project.adapter["roles"] = {"verify": "configured-verifier"}
    project.adapter["agents"] = {"allow": ["configured-*", "chef:*"]}
    request = {**project.request(role="verifier"), "actualRole": "chef:verifier", "files": [], "inputPaths": ["inputs"], "timeout": 5400}
    prepared, _, _ = controller.prepare(request)
    assert prepared["actualRole"] == "chef:verifier"
    assert prepared["files"] == [] and prepared["inputKinds"] == {"inputs": "directory"}
    assert project.adapter["roles"] == {"verify": "configured-verifier"}
    with pytest.raises(ValueError, match="capability"):
        controller.prepare({**request, "actualRole": "chef:dev-medium"})
    project.adapter["agents"]["allow"] = ["configured-*"]
    with pytest.raises(ValueError, match="agents.allow"):
        controller.prepare(request)


def test_verifier_plan_is_bound_to_its_unit_and_content(project):
    from chef.locations import PLUGIN_ROOT
    from chef.workers.verification import permitted

    path = project.state / "sample-mission/check-plan.json"
    path.write_text(json.dumps({"commands": [{"argv": ["checker"]}]}), encoding="utf-8")
    request = {**project.request(role="verifier"), "files": [], "verificationPlan": str(path)}
    prepared, _, owner = controller.prepare(request)
    owner["verification"] = prepared["verification"]
    data = {"role": "verifier", "owner": owner, "cwd": str(project.root)}
    script = str(PLUGIN_ROOT / "skills/mission/scripts/mission_state.py")
    arguments = ["--runtime", "claude", "verify", "U1", "--plan", str(path)]
    assert permitted(script, arguments, data)
    assert not permitted(script, ["complete", "U1"], data)
    path.write_text(json.dumps({"commands": [{"argv": ["changed-checker"]}]}), encoding="utf-8")
    assert not permitted(script, arguments, data)


def test_regular_file_replaced_by_directory_requires_inspection(project, monkeypatch):
    choose(monkeypatch, "claude")
    target = project.root / "output.txt"
    target.write_text("old file", encoding="utf-8")
    request = {**project.request(), "files": ["output.txt"]}
    job = controller.dispatch(request, store=project.store)
    target.unlink()
    target.mkdir()
    result = controller.native_result(job["key"], job["token"],
                                      {"ok": True, "evidence": ["source.txt"]}, store=project.store)
    assert result["status"] == "needs-inspection"
    assert result["result"]["files"]["output.txt"]["kind"] == "invalid-path"
    assert controller.reconcile(job["key"], job["token"], ["source.txt"], store=project.store)["status"] == "failed"


def test_new_exact_file_under_existing_directory_completes_normally(project, monkeypatch):
    choose(monkeypatch, "claude")
    (project.root / "artifacts").mkdir()
    request = {**project.request(), "files": ["artifacts/leaf.txt"]}
    job = controller.dispatch(request, store=project.store)
    (project.root / "artifacts/leaf.txt").write_text("new file", encoding="utf-8")
    result = controller.native_result(job["key"], job["token"],
                                      {"ok": True, "evidence": ["artifacts/leaf.txt"]}, store=project.store)
    assert result["status"] == "completed"
    assert isinstance(result["result"]["files"]["artifacts/leaf.txt"], str)


@pytest.mark.parametrize("role", ["implement", "review"])
def test_input_path_shape_failure_is_collected_before_inspection(project, monkeypatch, role):
    choose(monkeypatch, "claude")
    request = project.request(role=role)
    request["inputPaths"].append("future-input")
    job = controller.dispatch(request, store=project.store)
    (project.root / "future-input").mkdir()
    if role == "review":
        with pytest.raises(ValueError, match="review inputs changed"):
            controller.native_result(job["key"], job["token"],
                                     {"ok": True, "evidence": ["source.txt"]}, store=project.store)
        result = project.store.get(job["key"])
    else:
        result = controller.native_result(job["key"], job["token"],
                                          {"ok": True, "evidence": ["source.txt"]}, store=project.store)
    assert result["status"] == "needs-inspection"
    assert result["result"]["after"]["future-input"]["kind"] == "invalid-path"
    assert controller.reconcile(job["key"], job["token"], ["source.txt"], store=project.store)["status"] == "failed"


def test_unreadable_output_is_recorded_without_losing_other_hashes(project, monkeypatch):
    choose(monkeypatch, "claude")
    request = project.request()
    request["files"].append("future.txt")
    job = controller.dispatch(request, store=project.store)
    target = project.root / "future.txt"
    target.write_text("synthetic output", encoding="utf-8")
    original_read = Path.read_bytes

    def read(path):
        if path == target:
            raise PermissionError("synthetic denial")
        return original_read(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    result = controller.native_result(job["key"], job["token"],
                                      {"ok": True, "evidence": ["source.txt"]}, store=project.store)
    assert result["status"] == "needs-inspection"
    assert result["result"]["files"]["future.txt"] == {"kind": "unreadable", "error": "PermissionError"}
    assert result["result"]["files"]["source.txt"] == job["request"]["beforeFiles"]["source.txt"]
    assert controller.reconcile(job["key"], job["token"], ["source.txt"], store=project.store)["status"] == "failed"


def test_replaced_output_link_is_recorded_without_reading_its_target(project, monkeypatch, tmp_path):
    choose(monkeypatch, "claude")
    request = project.request()
    request["files"].append("future.txt")
    job = controller.dispatch(request, store=project.store)
    outside = tmp_path / "outside.txt"
    outside.write_text("unrelated content", encoding="utf-8")
    try:
        (project.root / "future.txt").symlink_to(outside)
    except OSError:
        pytest.skip("symbolic links unavailable")
    original_read = Path.read_bytes

    def read(path):
        if path.name in ("future.txt", "outside.txt"):
            pytest.fail("must not read a changed output link")
        return original_read(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    result = controller.native_result(job["key"], job["token"],
                                      {"ok": True, "evidence": ["source.txt"]}, store=project.store)
    assert result["status"] == "needs-inspection"
    assert result["result"]["files"]["future.txt"]["kind"] == "invalid-path"
    assert controller.reconcile(job["key"], job["token"], ["source.txt"], store=project.store)["status"] == "failed"
    assert outside.read_text(encoding="utf-8") == "unrelated content"


def test_detached_directory_output_retains_result_until_inspected(project, monkeypatch):
    choose(monkeypatch, "grok")
    request = project.request()
    request["files"].append("artifacts")
    job = controller.dispatch(request, store=project.store, launch=lambda *args: None)

    def run(*args, **kwargs):
        (project.root / "artifacts").mkdir()
        return {"ok": True, "result": "synthetic worker finished"}

    monkeypatch.setattr(controller.backends, "run", run)
    result = controller.supervise(job["key"], job["token"], store=project.store)
    assert result["status"] == "needs-inspection"
    assert result["result"]["result"] == "synthetic worker finished"
    assert result["result"]["files"]["artifacts"]["kind"] == "invalid-path"
    assert controller.reconcile(job["key"], job["token"], ["source.txt"], store=project.store)["status"] == "failed"


@pytest.mark.parametrize("first,second", [("future", "future/leaf.txt"), ("future/leaf.txt", "future")])
def test_missing_parent_and_child_scopes_conflict(project, monkeypatch, first, second):
    choose(monkeypatch, "claude")
    request = {**project.request(), "files": [first], "inputPaths": []}
    controller.dispatch(request, store=project.store)
    with pytest.raises(ValueError, match="scope conflicts"):
        controller.dispatch({**request, "requestId": "overlapping", "files": [second]}, store=project.store)
