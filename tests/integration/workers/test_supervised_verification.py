"""Managed verifiers use one real, owner-bound execution across model backends."""

import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from chef.infrastructure.fingerprints import execution_digest
from chef.infrastructure import configuration
from chef.health import service as health
from chef.mission import state
from chef.verification.contracts import VerificationError
from chef.workers import backends, context, controller, identity, read_operations, role_settings, routing, verification
from chef.workers.store import Store
from tests.support import open_mission


@pytest.fixture
def verification_job(tmp_path, monkeypatch):
    root, folder, plan = open_mission(tmp_path, monkeypatch)
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.delenv(context.ENV, raising=False)
    role_settings.ensure_global()
    registered = folder / "plan.json"
    registered.write_text(json.dumps(plan), encoding="utf-8")
    directory = tmp_path / "attempt"
    directory.mkdir()
    context_path = directory / "context.json"
    located = configuration.locate(root, "codex")
    adapter = configuration.read_adapter(located.adapter_path, "codex")
    unit = state.require_unit(state.read_table(folder / state.UNITS_FILE, state.UNIT_HEADER), "M1")
    data = {"schema": 1, "pid": os.getpid(), "digest": execution_digest(), "role": "verifier", "phase": "work",
            "backend": "claude", "cwd": str(root), "guard": None, "contextPath": str(context_path),
            "verificationStatus": "running", "readOperations": read_operations.bind({}, str(root)),
            "owner": {"runtime": "codex", "session": "s1", "mission": "m1", "state": str(folder.parent),
                      "supervisedVerification": True, "files": [],
                      "adapterDigest": controller.digest(adapter), "unitContract": state.unit_contracts.identity(unit),
                      "verification": {"unit": "M1", "path": str(registered),
                                       "sha256": hashlib.sha256(registered.read_bytes()).hexdigest()}}}
    context_path.write_text(json.dumps(data), encoding="utf-8")
    return data, root, folder, directory, adapter


def test_all_model_candidates_advertise_registered_verification_not_shell(tmp_path, monkeypatch):
    monkeypatch.setattr(backends, "auth", lambda *a, **k: "fixture")
    monkeypatch.setattr(backends, "role_config", lambda *a, **k: {"model": "fixture", "effort": "", "sources": {}})
    monkeypatch.setattr(backends, "role_policy", lambda *a, **k: "fixture")
    rows = backends.candidates({}, str(tmp_path), "verifier", bound_verification=True)
    assert {row["runtime"] for row in rows} == set(backends.RUNTIMES)
    for row in rows:
        assert row["available"] is True
        assert backends.REGISTERED_VERIFICATION in row["capabilities"]
        assert not {"Bash", "PowerShell"}.intersection(row["tools"])
    ordinary = backends.candidates({}, str(tmp_path), "dev-small", bound_verification=True)
    assert all(backends.REGISTERED_VERIFICATION not in row["capabilities"] for row in ordinary)


def test_admission_can_route_bound_verifier_to_grok_but_not_as_shell(verification_job, monkeypatch):
    data, root, folder, _, _ = verification_job
    (folder.parent / "ACTIVE").write_text('{"id":"m1","session":"s1","runtime":"claude"}', encoding="utf-8")
    monkeypatch.setattr(health, "run", lambda *a, **k: {"status": "healthy"})
    monkeypatch.setattr(backends, "auth", lambda *a, **k: "fixture")
    value = {"requestId": "verify", "project": str(root), "mission": "m1", "unit": "M1", "role": "verifier",
             "ownerSession": "s1", "ownerRuntime": "claude", "prompt": "check the unit",
             "managedExecution": True, "verificationPlan": data["owner"]["verification"]["path"], "mode": "grok"}
    request, adapter, owner = controller.prepare(value)
    assert request["requiredCapabilities"] == [backends.REGISTERED_VERIFICATION]
    assert not request["requiredTools"]
    candidates = controller.available_candidates(adapter, request, owner)
    assert routing.select(candidates, role="verifier", required_tools=request["requiredTools"])["runtime"] == "grok"
    explicit, adapter, owner = controller.prepare({**value, "requiredTools": ["Bash"]})
    with pytest.raises(ValueError, match="no available worker"):
        routing.select(controller.available_candidates(adapter, explicit, owner), role="verifier",
                       required_tools=explicit["requiredTools"])


def private_policy(data, root, *, allow):
    script = root / "private_policy.py"
    script.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "request = json.load(sys.stdin)\n"
        "Path('observed-invocation.json').write_text(json.dumps(request), encoding='utf-8')\n"
        f"print(json.dumps({{'hookSpecificOutput': {{'permissionDecision': {'allow' if allow else 'deny'!r}, "
        "'permissionDecisionReason': 'project scope denied'}}))\n",
        encoding="utf-8",
    )
    data["guard"] = [sys.executable, str(script)]
    Path(data["contextPath"]).write_text(json.dumps(data), encoding="utf-8")


def reserve_attempt(data, root):
    owner = data["owner"]
    (Path(owner["state"]) / "ACTIVE").write_text(json.dumps({
        "id": owner["mission"], "session": owner["session"], "runtime": owner["runtime"],
    }), encoding="utf-8")
    owner["unit"] = owner["verification"]["unit"]
    request = {"project": str(root), "ownerRuntime": owner["runtime"], "ownerSession": owner["session"],
               "mission": owner["mission"], "unit": owner["unit"], "role": data["role"], "files": owner["files"],
               "actualRole": "verifier",
               "verification": owner["verification"], "adapterDigest": owner["adapterDigest"],
               "unitContract": owner["unitContract"], "implementation": data["digest"], "inputDigest": "fixture"}
    store = Store(root.parent / "worker-store")
    job = store.reserve(request, [{"runtime": data["backend"], "available": True, "roles": ["verifier"], "tools": []}])
    store.start(job["key"], job["token"], os.getpid())
    owner["lease"] = {"key": job["key"], "token": job["token"], "store": str(store.root)}
    directory = store.root / "attempts" / job["key"] / job["token"]
    directory.mkdir(parents=True)
    data["cancelPath"] = str(directory / "cancel.json")
    identity.bind_context(data)
    Path(data["contextPath"]).write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize(("backend", "owner_runtime"),
                         [("claude", "codex"), ("codex", "grok"), ("grok", "claude")])
def test_supervisor_runs_real_cli_and_does_not_repeat(verification_job, backend, owner_runtime):
    data, root, _, directory, _ = verification_job
    data["backend"] = backend
    data["owner"]["runtime"] = owner_runtime
    location = configuration.locate(root, owner_runtime)
    data["owner"]["adapterDigest"] = controller.digest(configuration.read_adapter(location.adapter_path, owner_runtime))
    reserve_attempt(data, root)
    private_policy(data, root, allow=True)
    evidence = backends.run_registered_verification(data, duration=35, directory=directory)
    assert evidence["status"] == "pass"
    assert evidence["executionCounts"] == {"executed": 1, "reused": 0}
    assert Path(evidence["receipt"]).is_file() and (root / "runs").read_text() == "x"
    observed = json.loads((root / "observed-invocation.json").read_text(encoding="utf-8"))
    assert observed == {"tool_name": "ChefVerification", "cwd": str(root),
                        "agent_id": identity.attempt_actor(data), "session_id": data["owner"]["session"],
                        "chef_worker_session": None,
                        "tool_input": {"argv": verification.invocation(data)}}
    argv = observed["tool_input"]["argv"]
    assert argv[argv.index("--runtime") + 1] == owner_runtime
    with pytest.raises(ValueError, match="already has an interpreter result"):
        backends.run_registered_verification(data, duration=35, directory=directory)
    assert (root / "runs").read_text() == "x"


def test_guard_denial_does_not_start_registered_command(verification_job):
    data, root, _, directory, _ = verification_job
    private_policy(data, root, allow=False)
    with pytest.raises(ValueError, match="project scope denied"):
        backends.run_registered_verification(data, duration=35, directory=directory)
    assert not (root / "runs").exists()
    assert not verification.supervisor_result_path(data).exists()


def test_failed_verification_is_not_a_pass_and_tampered_receipt_is_rejected(verification_job):
    data, root, _, directory, _ = verification_job
    (root / "check.py").write_text("raise SystemExit(7)\n", encoding="utf-8")
    evidence = backends.run_registered_verification(data, duration=35, directory=directory)
    assert evidence["status"] == "fail"
    assert evidence["executionCounts"] == {"executed": 1, "reused": 0}
    with pytest.raises(VerificationError, match="conflicting owner, unit or outcome"):
        verification.supervisor_result(data, exit_code=0)
    Path(evidence["receipt"]).write_text("{}", encoding="utf-8")
    with pytest.raises(VerificationError, match="receipt differs from interpreter output"):
        verification.supervisor_result(data, exit_code=1)


def test_attempt_uses_verified_outcome_even_when_model_summary_says_pass(verification_job, monkeypatch):
    data, root, _, directory, _ = verification_job
    with (root / "check.py").open("a", encoding="utf-8") as stream:
        stream.write("raise SystemExit(7)\n")
    monkeypatch.setattr(backends, "auth", lambda *a, **k: "fake-model")
    monkeypatch.setattr(backends, "role_config",
                        lambda *a, **k: {"model": "inherit", "effort": "inherit", "instructions": "test"})
    monkeypatch.setattr(backends, "command", lambda *a, probe=False, **k: ["fake-model", "probe" if probe else "work"])
    monkeypatch.setattr(backends.observations, "collect", lambda *a, **k: {})
    real_run = backends.process.run
    observed = []

    def process_run(argv, prompt, *, env, **kwargs):
        if argv[0] != "fake-model":
            observed.append("verify")
            return real_run(argv, prompt, env=env, **kwargs)
        phase = argv[1]
        observed.append(phase)
        path = Path(env[context.ENV])
        live = json.loads(path.read_text(encoding="utf-8"))
        Path(live["ready"]).write_text(live["digest"], encoding="utf-8")
        if phase == "probe":
            payload = {"han_worker": live, "tool_name": "Bash", "tool_input": {"command": context.PROBE}}
            denial = context.denial(payload)
            assert denial
            context.acknowledge(payload, denial)
        else:
            assert live["verificationStatus"] == "finished"
            assert "Do not execute it again" in path.with_name("prompt.txt").read_text(encoding="utf-8")
            assert context.denial({"han_worker": live, "tool_name": "Bash"})
        return SimpleNamespace(returncode=0, stderr="", stdout=json.dumps({"type": "result", "result": "pass"}))

    monkeypatch.setattr(backends.process, "run", process_run)
    result = backends.run("grok", "verifier", "verify", cwd=str(root), owner=data["owner"], context_dir=directory)
    assert observed == ["probe", "verify", "work"]
    assert result["ok"] is False and result["errorCode"] == "verification_failed"
    assert result["verification"]["status"] == "fail"
    assert (root / "runs").read_text() == "x"


def test_child_rejects_a_revoked_reservation_even_without_project_policy(verification_job):
    data, root, _, directory, _ = verification_job
    reserve_attempt(data, root)
    Path(data["cancelPath"]).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="did not produce authentic evidence"):
        backends.run_registered_verification(data, duration=35, directory=directory)
    assert "revoked" in (directory / "verification.stderr.log").read_text(encoding="utf-8")
    assert not (root / "runs").exists()


def test_child_rejects_plan_drift_and_model_phase(verification_job, monkeypatch):
    data, root, folder, _, adapter = verification_job
    monkeypatch.setenv(context.ENV, data["contextPath"])
    path = Path(data["owner"]["verification"]["path"])
    args = SimpleNamespace(id="M1", plan=str(path), force=False, coordinator=False)
    ctx = state.Context(adapter, str(folder.parent), folder.name, "codex", str(root))
    assert verification.supervisor_plan(ctx, args)[1]["commands"]
    path.write_text('{}', encoding="utf-8")
    with pytest.raises(state.StateError, match="plan changed"):
        state.cmd_verify(ctx, args)
    data["verificationStatus"] = "finished"
    Path(data["contextPath"]).write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(state.StateError, match="registered owner, unit or operation"):
        state.cmd_verify(ctx, args)
    assert not (root / "runs").exists()


def test_command_uses_checked_bytes_when_plan_is_replaced_after_read(verification_job, monkeypatch):
    data, root, folder, _, adapter = verification_job
    monkeypatch.setenv(context.ENV, data["contextPath"])
    path = Path(data["owner"]["verification"]["path"])
    original_read = Path.read_bytes
    reads = []

    def replace_after_read(target):
        raw = original_read(target)
        if target == path:
            reads.append(raw)
            path.write_text("{}", encoding="utf-8")
        return raw

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    args = SimpleNamespace(id="M1", plan=str(path), force=False, coordinator=False)
    ctx = state.Context(adapter, str(folder.parent), folder.name, "codex", str(root))
    state.cmd_verify(ctx, args)
    assert len(reads) == 1
    assert (root / "runs").read_text() == "x"
    assert verification.supervisor_result(data, args.exit_code)["status"] == "pass"
