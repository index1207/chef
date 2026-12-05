"""Verified project-facing identity for live, scoped worker attempts."""

import hashlib
import json
import os
from pathlib import Path
import re

from chef.infrastructure.paths import inside_real_root, same_path
from chef.infrastructure.storage import atomic_write_json
from chef.verification.execution import process_owner_alive
from chef.workers.native_identity import authority_files as native_authority_files, discover_native, matches_native_hook, verify_native


API_VERSION = 1
SESSION = re.compile(r"[A-Za-z0-9_.:-]{1,200}\Z")
KEY = re.compile(r"[0-9a-f]{64}\Z")
TOKEN = re.compile(r"[0-9a-f]{32}\Z")
SESSION_FILE = "worker-session.json"
SUPERVISOR_OPERATIONS = frozenset(("ChefVerification", "ChefWorkerPrepare", "ChefWorkerFinalize"))


def authority_files():
    return (*native_authority_files(), Path(__file__).resolve())


def attempt_actor(data):
    lease = data.get("owner", {}).get("lease")
    if not lease:
        return "chef-" + data["backend"] + "-worker"
    return "chef-worker-" + hashlib.sha256(
        (lease["key"] + "\0" + lease["token"] + "\0" + data["backend"]).encode()).hexdigest()


def observed_session(data):
    path = Path(data["contextPath"]).parent / SESSION_FILE
    if path.is_symlink():
        raise ValueError("worker session observation cannot follow a symbolic link")
    with path.open("rb") as stream:
        raw = stream.read(1025)
    if len(raw) > 1024:
        raise ValueError("worker session observation is too large")
    value = json.loads(raw)
    if (value.get("actor") != attempt_actor(data) or value.get("backend") != data["backend"]
            or not SESSION.fullmatch(value.get("session", ""))):
        raise ValueError("worker session observation differs from the current attempt")
    return value["session"]


def remember_session(data, session):
    if not isinstance(session, str) or not SESSION.fullmatch(session):
        raise ValueError("native hook did not report a valid worker session")
    path = Path(data["contextPath"]).parent / SESSION_FILE
    if path.exists() or path.is_symlink():
        if observed_session(data) != session:
            raise ValueError("worker native session changed during the attempt")
    else:
        atomic_write_json(path, {"actor": attempt_actor(data), "backend": data["backend"],
                                 "session": session}, durable=True)


def _attempt_path(lease):
    return Path(lease["store"]) / "attempts" / lease["key"] / lease["token"]


def bind_context(data):
    """The supervisor ties its hook file to the existing private reservation."""
    if lease := data["owner"].get("lease"):
        marker = _attempt_path(lease) / "project-worker-context.json"
        atomic_write_json(marker, {"path": data["contextPath"], "backend": data["backend"],
                                   "actor": attempt_actor(data)}, durable=True)


def _reservation(data):
    from chef.workers import admission, controller
    from chef.workers.store import Store

    owner = data["owner"]
    lease = owner.get("lease") or {}
    if (not KEY.fullmatch(lease.get("key", "")) or not TOKEN.fullmatch(lease.get("token", ""))
            or not isinstance(lease.get("store"), str) or not Path(lease["store"]).is_absolute()):
        raise ValueError("worker has no live Chef reservation")
    home = Path(os.path.normcase(os.path.realpath(lease["store"])))
    if home not in admission.known_stores(data["cwd"]):
        raise ValueError("worker reservation store is not bound to the workspace")
    store = Store(home)
    record = store.get(lease["key"], reconcile=False)
    if (not record or record.get("token") != lease["token"] or record.get("status") != "running"
            or record.get("pid") != data["pid"] or not process_owner_alive(record)
            or record.get("route", {}).get("runtime") != data["backend"]):
        raise ValueError("worker reservation expired or differs from this runtime attempt")
    directory = home / "attempts" / lease["key"] / lease["token"]
    marker = directory / "project-worker-context.json"
    if marker.is_symlink():
        raise ValueError("worker context binding cannot follow a symbolic link")
    with marker.open("rb") as stream:
        raw = stream.read(4097)
    if len(raw) > 4096 or json.loads(raw) != {"path": data["contextPath"], "backend": data["backend"],
                                            "actor": attempt_actor(data)}:
        raise ValueError("hook context was not bound by the live supervisor")
    if (not same_path(data["cancelPath"], directory / "cancel.json")
            or (directory / "cancel.json").exists()):
        raise ValueError("worker cancellation authority differs or was revoked")
    request = record["request"]
    if (request.get("implementation") != data["digest"] or not same_path(request["project"], data["cwd"])
            or (request["ownerRuntime"], request["ownerSession"], request["mission"], request["unit"], request["role"])
            != (owner["runtime"], owner["session"], owner["mission"], owner.get("unit"), data["role"])
            or request.get("files", []) != owner.get("files", [])
            or request.get("verification") != owner.get("verification")):
        raise ValueError("worker scope differs from the frozen Chef reservation")
    adapter, live_owner = controller.ownership(request)
    if controller.digest(adapter) != request["adapterDigest"] or not same_path(live_owner["state"], owner["state"]):
        raise ValueError("worker authority or active owner changed")
    return request, lease["key"]


def verify_reservation(data):
    """Require the live supervisor and frozen job without exporting lease data."""
    _reservation(data)


def verify_supervisor_argv(data, payload):
    from chef.workers import verification

    operation = payload.get("tool_name")
    inputs = payload.get("tool_input") or {}
    if operation in ("ChefWorkerPrepare", "ChefWorkerFinalize"):
        if (inputs or data.get("role") not in ("dev-small", "dev-medium")
                or not same_path(payload.get("cwd", ""), data["cwd"])):
            raise ValueError("worker lifecycle operation differs from the live job")
        if operation == "ChefWorkerFinalize":
            observed_session(data)
        return
    argv = inputs.get("argv")
    if (operation != "ChefVerification" or not isinstance(argv, list)
            or not same_path(payload.get("cwd", ""), data["cwd"]) or argv != verification.invocation(data)):
        raise ValueError("supervisor may execute only the exact registered verification")


def from_hook(payload, *, runtime=None):
    """Load authority from the live hook environment, not from caller-supplied JSON."""
    from chef.workers import context

    data = context.read()
    if not data or data.get("phase") != "work" or (runtime is not None and runtime != data["backend"]):
        raise ValueError("request has no matching live managed worker context")
    request, key = _reservation(data)
    actor = attempt_actor(data)
    if (payload.get("agent_id") != actor or payload.get("session_id") != request["ownerSession"]):
        raise ValueError("project hook identity differs from the live reservation")
    operation = payload.get("tool_name")
    if operation in SUPERVISOR_OPERATIONS:
        if os.getppid() != data["pid"]:
            raise ValueError("this operation must come directly from the worker supervisor")
        verify_supervisor_argv(data, payload)
        session = observed_session(data) if operation == "ChefWorkerFinalize" else None
    else:
        session = observed_session(data)
        if payload.get("chef_worker_session") != session:
            raise ValueError("hook no longer matches the observed native worker session")
    inputs = {}
    for path, item in request.get("before", {}).items():
        if request.get("inputKinds", {}).get(path) == "file" and isinstance(item, str):
            if not inside_real_root(data["cwd"], Path(data["cwd"], path)):
                raise ValueError("frozen worker input no longer resolves inside its workspace")
            inputs[path] = item
    return {"project": data["cwd"], "mission": request["mission"], "unit": request["unit"],
            "ownerSession": request["ownerSession"], "ownerRuntime": request["ownerRuntime"],
            "runtime": data["backend"], "workerSession": session, "agentId": actor, "role": data["role"],
            "nativeRole": request["actualRole"], "files": request["files"], "inputs": inputs,
            "jobKey": key, "scopeDigest": request["inputDigest"],
            "attemptId": hashlib.sha256((key + "\0" + data["owner"]["lease"]["token"]).encode()).hexdigest(),
            "supervisorOperation": operation if operation in SUPERVISOR_OPERATIONS else None}
