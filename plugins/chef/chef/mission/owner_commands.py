"""Join a literal compatibility CLI action to the native mission owner.

Only Chef's own selected operations use this protocol. It neither grants
shell permission nor replaces host access controls.
"""

import hashlib
import json
import os
import time
from pathlib import Path

from chef.infrastructure import configuration, user_config
from chef.infrastructure.errors import UsageError
from chef.infrastructure.fingerprints import execution_digest
from chef.infrastructure.locking import FileLock
from chef.infrastructure.paths import same_path
from chef.infrastructure.storage import atomic_write_json, make_private_directory
from chef.locations import PLUGIN_ROOT


TTL_SECONDS = 120
RUNTIMES = ("claude", "codex", "grok")
STATE_SCRIPTS = (
    PLUGIN_ROOT / "skills/mission/scripts/mission_state.py",
    PLUGIN_ROOT / "codex/skills/chef-mission/scripts/mission_state.py",
)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _worker_action(argv):
    args = list(argv)
    if args[:1] == ["--home"]:
        args = args[2:]
    elif args and args[0].startswith("--home="):
        args = args[1:]
    return bool(args and args[0] in ("run", "dispatch"))


def _bound_review(argv):
    args = list(argv)
    context_flags = ("--runtime", "--project", "--mission")
    while args:
        if args[0] in context_flags:
            args = args[2:]
        elif args[0].split("=", 1)[0] in context_flags:
            args = args[1:]
        else:
            break
    return args[:1] == ["review"] and any(arg == "--job" or arg.startswith("--job=") for arg in args[1:])


def _route(script, argv, cwd):
    if not argv or any(arg in ("-h", "--help") for arg in argv):
        return None
    try:
        entry = (Path(cwd) / script).resolve()
    except (OSError, RuntimeError, ValueError):
        # An unresolvable third-party executable is not a Chef control call.
        return None
    if same_path(entry, PLUGIN_ROOT / "chef_cli.py"):
        if argv[0] == "worker" and _worker_action(argv[1:]):
            return "worker", argv[1:]
        if _bound_review(argv):
            return "review", argv
    if same_path(entry, PLUGIN_ROOT / "worker.py") and _worker_action(argv):
        return "worker", argv
    if _bound_review(argv) and any(same_path(entry, path) for path in STATE_SCRIPTS):
        return "review", argv
    return None


def _literal_route(command, tool, cwd):
    from chef.guards.commands import control_invocation, single_command_tokens

    # Avoid shell parsing for the common case and program names not owned here.
    if not isinstance(command, str) or not any(name in command.casefold() for name in (
            "chef_cli.py", "worker.py", "mission_state.py")):
        return None
    try:
        values = single_command_tokens(command, tool)
        found = control_invocation(command, tool)
    except ValueError:
        return None
    if len(found) != 1:
        return None
    script, argv = found[0]
    if not argv or values[-len(argv):] != argv:
        return None
    return _route(script, argv, cwd)


def _snapshot(cwd, runtime):
    from chef.guards import mission

    try:
        located = configuration.locate(cwd, runtime)
        adapter = configuration.read_adapter(located.adapter_path, runtime)
    except UsageError as error:
        raise ValueError(str(error)) from error
    active = mission.read_active(mission.state_dir_of(located.project, adapter))
    if active.corrupt or not active.id or not active.session or active.runtime != runtime:
        raise ValueError("Chef operation requires a current ACTIVE owner")
    return {"project": os.path.realpath(located.project), "adapter": _digest(adapter),
            "active": active._asdict()}


def _path(cwd, route, argv):
    name = _digest([os.path.normcase(os.path.realpath(cwd)), route, list(argv)])
    return user_config.path().parent / "owner-commands" / (name + ".json")


def _read(path):
    if path.is_symlink():
        raise ValueError("Chef owner receipt cannot be a symbolic link")
    try:
        with path.open("rb") as stream:
            data = stream.read(8193)
    except FileNotFoundError:
        return None
    if len(data) > 8192:
        raise ValueError("Chef owner receipt exceeds its size limit")
    return json.loads(data)


def prepare(payload, command, tool):
    """Issue only for a literal owned action; unrelated shell yields no decision."""
    runtime = payload.get("han_runtime", "claude")
    cwd = payload.get("cwd")
    if runtime not in RUNTIMES or not isinstance(cwd, str) or not os.path.isabs(cwd):
        return None
    route = _literal_route(command, tool, cwd)
    if route is None:
        return None
    if payload.get("toolInputTruncated") or payload.get("tool_input_truncated"):
        raise ValueError("Chef owner operation requires complete native tool input")
    if (payload.get("agent_id") or payload.get("han_worker") or payload.get("han_hermes_worker")
            or not payload.get("session_id")):
        raise ValueError("Chef owner operation requires the native coordinator")
    action, argv = route
    snapshot = _snapshot(cwd, runtime)
    if snapshot["active"]["session"] != payload["session_id"]:
        raise ValueError("Chef owner operation does not match the native ACTIVE session")
    path = _path(cwd, action, argv)
    make_private_directory(path.parent)
    call = payload.get("tool_use_id") or payload.get("tool_call_id") or payload.get("call_id")
    call = _digest(call) if isinstance(call, str) and call else None
    with FileLock(str(path) + ".lock", "Chef owner command", timeout=2):
        previous = _read(path)
        if (call and isinstance(previous, dict) and previous.get("call") == call
                and previous.get("snapshot") == snapshot):
            # Two callbacks for one native call must not renew a consumed permit.
            return True
        atomic_write_json(path, {"schema": 1, "createdAt": time.time(), "implementation": execution_digest(),
                                 "snapshot": snapshot, "call": call, "consumed": False}, durable=True)
    return True


def consume(route, argv, *, project, mission, runtime, session):
    """At execution, validate and consume the host's receipt without any extra flag."""
    managed = os.environ.get("CHEF_WORKER_CONTEXT")
    if runtime == "hermes" and not managed:
        return
    if managed or os.environ.get("CHEF_HERMES_WORKER") or runtime not in RUNTIMES:
        raise ValueError("Chef owner operation requires the native coordinator")
    if not all(isinstance(value, str) and value for value in (project, mission, session)):
        raise ValueError("Chef owner operation requires a project, mission and owner session")
    cwd = os.getcwd()
    path = _path(cwd, route, argv)
    if not path.is_file():
        raise ValueError("Chef host hook did not authorize this owner operation; invoke it directly in the owner session")
    with FileLock(str(path) + ".lock", "Chef owner command", timeout=2):
        previous = _read(path)
        if (not isinstance(previous, dict) or previous.get("schema") != 1 or previous.get("consumed")
                or not isinstance(previous.get("createdAt"), (int, float))
                or not 0 <= time.time() - previous["createdAt"] <= TTL_SECONDS
                or previous.get("implementation") != execution_digest()):
            raise ValueError("Chef owner operation receipt is stale, consumed or invalid")
        snapshot = _snapshot(cwd, runtime)
        if (snapshot != previous.get("snapshot") or not same_path(project, snapshot["project"])
                or (mission, session) != (snapshot["active"]["id"], snapshot["active"]["session"])):
            raise ValueError("Chef owner operation no longer matches the project or ACTIVE session")
        atomic_write_json(path, {**previous, "consumed": True}, durable=True)
