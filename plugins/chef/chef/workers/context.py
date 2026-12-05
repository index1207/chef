"""Per-attempt hook context connecting an external CLI to its parent mission.

This is a cooperative tool policy. It does not sandbox arbitrary helper programs.
"""

import json
import os
from pathlib import Path

from chef.infrastructure.fingerprints import execution_digest as implementation_digest
from chef.infrastructure.locking import process_alive
from chef.infrastructure.paths import inside_real_root, is_link, same_literal_path, same_path
from chef.locations import PLUGIN_ROOT

ENV = "CHEF_WORKER_CONTEXT"
READ_ONLY = ("researcher", "code-reviewer", "reviewer-small")
SHELL_TOOLS = ("Bash", "PowerShell")
PROJECT_LIFECYCLE_TIMEOUT = 330
CONTROL_ENTRYPOINTS = tuple(PLUGIN_ROOT / name for name in (
    "chef_cli.py", "mission_control.py", "worker.py", "hooks/mission_entry.py",
    "skills/mission/scripts/mission_entry.py", "skills/mission/scripts/mission_state.py",
    "codex/skills/chef-mission/scripts/mission_entry.py", "codex/skills/chef-mission/scripts/mission_state.py",
    "grok/scripts/mission_entry.py",
))


def read():
    path = os.environ.get(ENV)
    if not path:
        return None
    source = Path(path)
    if not source.is_absolute() or is_link(source):
        raise ValueError("worker context must be an absolute, non-link file")
    value = json.loads(source.read_text(encoding="utf-8"))
    registered = value.get("contextPath")
    if value.get("owner", {}).get("lease") and (
            not isinstance(registered, str) or not Path(registered).is_absolute()
            or os.path.normcase(os.path.abspath(source)) != os.path.normcase(os.path.abspath(registered))):
        raise ValueError("worker context was read from a different file than the live registration")
    if (value.get("schema") != 1 or not process_alive(value["pid"])
            or value.get("digest") != implementation_digest()):
        raise ValueError("expired or incompatible Chef worker context")
    cancel_path = Path(value.get("cancelPath") or Path(path).parent / "cancel.json")
    if value.get("revoked") or cancel_path.exists():
        raise ValueError("Chef worker permission was revoked")
    owner = value["owner"]
    from chef.guards import mission

    active = mission.read_active(owner["state"])
    if (active.corrupt or active.id != owner["mission"] or active.session != owner["session"]
            or active.runtime not in ("", owner["runtime"])):
        raise ValueError("Chef worker parent ownership changed")
    return value


def normalize(payload, runtime):
    data = read()
    if data is None:
        return payload
    if payload.get("han_worker"):
        return payload
    if data["backend"] != runtime:
        raise ValueError("worker hook runtime differs from assigned backend")
    input_control = not ambient_shell(payload, data)
    cwd = os.path.realpath(payload.get("cwd") or data["cwd"])
    if input_control and not same_path(cwd, data["cwd"]) and not inside_real_root(data["cwd"], cwd):
        raise ValueError("worker tool cwd escaped its workspace")
    inputs = payload.get("tool_input")
    if input_control and isinstance(inputs, dict):
        for key in ("cwd", "workdir"):
            if inputs.get(key):
                target = os.path.realpath(os.path.join(cwd, inputs[key]))
                if not same_path(target, data["cwd"]) and not inside_real_root(data["cwd"], target):
                    raise ValueError("worker tool working directory escaped its workspace")
    if payload.get("hook_event_name") == "SessionStart" and data["phase"] == "work":
        from chef.workers.identity import remember_session, verify_reservation

        # The native listener reports its actual session inside the already
        # bound job. An expected ID is available for Claude/Grok and resumed Codex.
        session = payload.get("session_id")
        if data.get("expectedSession") and session != data["expectedSession"]:
            raise ValueError("native SessionStart differs from the launched worker session")
        if data["owner"].get("lease"):
            verify_reservation(data)
        remember_session(data, session)
    owner = data["owner"]
    actor, session = "chef-" + data["backend"] + "-worker", None
    if owner.get("lease"):
        from chef.workers.identity import attempt_actor, observed_session

        actor = attempt_actor(data)
        if data["phase"] == "work" and input_control:
            session = observed_session(data)
            if payload.get("session_id") != session:
                raise ValueError("native hook session differs from the observed worker")
    return {**payload, "session_id": owner["session"], "han_runtime": owner["runtime"],
            "agent_id": actor, "cwd": cwd, "chef_worker_session": session,
            "han_worker": data}


def project_denial(payload, data, *, supervisor=False):
    """Execute the workspace's fixed policy without passing lease credentials on stdin."""
    from chef.guards.policy import command_denial

    argv = data.get("guard")
    if not argv:
        return ""
    if not isinstance(argv, list) or any(not isinstance(arg, str) or not arg for arg in argv):
        return "invalid managed worker project policy command"
    owner = data["owner"]
    request = {key: value for key, value in payload.items() if key not in ("han_worker", "han_hermes_worker")}
    if owner.get("lease"):
        from chef.workers import identity

        try:
            if supervisor:
                identity.verify_supervisor_argv(data, request)
            elif request.get("tool_name") in identity.SUPERVISOR_OPERATIONS:
                return "the worker cannot invoke a supervisor-only tool"
            request.update(session_id=owner["session"], agent_id=identity.attempt_actor(data),
                           chef_worker_session=None if supervisor else identity.observed_session(data))
        except (OSError, ValueError) as error:
            return str(error)
    env = {**os.environ, ENV: str(data["contextPath"])} if data.get("contextPath") else None
    timeout = PROJECT_LIFECYCLE_TIMEOUT if supervisor and request.get("tool_name") in (
        "ChefWorkerPrepare", "ChefWorkerFinalize") else 45
    return command_denial(argv, request, request.get("cwd") or data["cwd"], env=env, timeout=timeout,
                          messages={"error": "worker policy unavailable: ", "failed": "worker policy failed: ",
                                    "json": "invalid worker policy response", "denied": "worker policy: "})


def project_lifecycle(data, operation):
    if data["owner"].get("lease") and data.get("guard") and data["role"] in ("dev-small", "dev-medium"):
        denied = project_denial({"tool_name": operation, "tool_input": {}, "cwd": data["cwd"]}, data, supervisor=True)
        if denied:
            raise ValueError(denied)


def acknowledge(payload, denied):
    data = payload.get("han_worker")
    inputs = payload.get("tool_input") or {}
    if data and denied and data.get("phase") == "work" and data.get("contextPath"):
        from chef.infrastructure.storage import atomic_write_json

        target = Path(data["contextPath"]).parent / "blocked.json"
        previous = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
        count = previous.get("count", 0) + 1 if previous.get("reason") == denied else 1
        command = inputs.get("command", "") if isinstance(inputs, dict) else ""
        atomic_write_json(target, {"reason": denied, "command": command, "count": count})


def chef_controls(payload, data):
    """Recognize only actual Chef entrypoints, never unrelated script names."""
    from chef.guards.commands import control_invocation

    tool = payload.get("tool_name")
    inputs = payload.get("tool_input")
    command = inputs.get("command") if isinstance(inputs, dict) else None
    if tool not in SHELL_TOOLS or not isinstance(command, str):
        return []
    cwd = payload.get("cwd") or data["cwd"]
    effective = os.path.join(cwd, inputs.get("workdir") or inputs.get("cwd") or "")
    issuer = data.get("readOperations", {}).get("entrypoint", {}).get("path")
    trusted = (*CONTROL_ENTRYPOINTS, issuer) if isinstance(issuer, str) else CONTROL_ENTRYPOINTS
    return [(script, arguments) for script, arguments in control_invocation(command, tool)
            if (script in ("han-mission", "chef-mission") and arguments[:1] in (["open"], ["resume"], ["close"]))
            or any(same_literal_path(os.path.join(effective, script), entry) for entry in trusted)]


def ambient_shell(payload, data):
    """An ordinary role's shell is authorized by its host, not the project callback."""
    return (payload.get("tool_name") in SHELL_TOOLS and data["role"] not in READ_ONLY
            and not data["owner"].get("supervisedVerification") and not chef_controls(payload, data))


def denial(payload):
    data = payload.get("han_worker")
    if not data:
        return ""
    from chef.guards import questions

    tool = str(payload.get("tool_name") or "")
    inputs = payload.get("tool_input") or {}
    if data["phase"] != "work":
        return "worker context phase is invalid"
    if ambient_shell(payload, data):
        return ""
    # A structured patch may use a native string payload. It is still a
    # structured edit and uses the same scoped target extraction.
    if not isinstance(inputs, dict) and not (tool in ("apply_patch", "ApplyPatch") and isinstance(inputs, str)):
        return "worker tool input must be an object"
    command = str(inputs.get("command") or "") if isinstance(inputs, dict) else ""
    if data["owner"].get("supervisedVerification") and tool in ("Bash", "PowerShell", "ChefVerification"):
        return "registered verification runs once through the Chef supervisor"
    if tool in ("Agent", "Task", "spawn_subagent") or tool.endswith("spawn_agent"):
        return "role workers cannot delegate more work"
    if isinstance(inputs, dict) and inputs.get("run_in_background"):
        return "role workers cannot detach background commands"
    from chef.guards.commands import readonly, single_control_invocation
    from chef.workers.read_operations import invocation_denial as read_query_denial, native_read_denial, readonly_shell_denial

    read_query = read_query_denial(payload)
    if read_query:
        return read_query
    read_scope = native_read_denial(payload)
    if read_scope:
        return read_scope
    control_read = read_query is not None
    controls = chef_controls(payload, data)
    if controls and not control_read:
        from chef.workers.verification import permitted, invocation_denial, control_read_denial

        null_stdin = False
        try:
            invocation = single_control_invocation(command, tool)
        except ValueError as error:
            # Only an owner-bound verifier can opt into POSIX null stdin.
            if data.get("role") != "verifier" or not data.get("owner", {}).get("verification"):
                return str(error)
            try:
                invocation = single_control_invocation(command, tool, allow_stdin_null=True)
                null_stdin = True
            except ValueError as error:
                return str(error)
        if invocation is None or len(controls) != 1:
            return "worker control operation requires one literal Chef invocation"
        script, arguments = invocation
        if not permitted(script, arguments, data):
            if null_stdin:
                return invocation_denial(script, arguments, data)
            from chef.workers.read_operations import read_base

            read_denial = control_read_denial(script, arguments, data, cwd=read_base(payload, data))
            if read_denial is None:
                return invocation_denial(script, arguments, data)
            if read_denial:
                return read_denial
            control_read = True
    if tool in SHELL_TOOLS and not control_read:
        read_scope = readonly_shell_denial(payload)
        if read_scope:
            return read_scope
    allowed = {"Read", "Grep", "Glob", "WebFetch", "WebSearch"}
    if data["role"] not in READ_ONLY or readonly(command, tool) or control_read:
        allowed.update(("Bash", "PowerShell"))
    if data["role"] in ("dev-small", "dev-medium"):
        allowed.update(("Write", "Edit", "MultiEdit", "NotebookEdit", "apply_patch", "ApplyPatch"))
    if tool not in allowed:
        return "tool is outside the assigned worker role; the requested operation is not an available read capability"
    if tool in SHELL_TOOLS:
        # Explicit Chef controls and scoped reads were validated above by their
        # own interfaces. Do not judge their shell text again in an extension.
        return ""
    targets = questions.tool_targets(payload)
    for target in targets:
        path = os.path.realpath(os.path.join(payload["cwd"], target))
        if not inside_real_root(data["cwd"], path):
            return "worker write escaped its workspace"
        relative = Path(os.path.relpath(path, data["cwd"]))
        if any(part.casefold() in (".git", ".chef", ".claude", ".codex", ".grok", ".hermes")
               for part in relative.parts):
            return "worker cannot change executable policy or repository metadata"
        state = data["owner"]["state"]
        if same_path(path, state) or inside_real_root(state, path) or inside_real_root(path, state):
            return "worker cannot change parent mission state"
        files = data["owner"].get("files", [])
        if files and not any(same_path(path, os.path.join(data["cwd"], item)) for item in files):
            return "worker write is outside the assigned files"
    return project_denial(payload, data)
