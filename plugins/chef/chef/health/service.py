"""Project health using shared role bindings and optional declared providers."""

import contextlib
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from chef.health import managed
from chef.infrastructure import configuration, user_config
from chef.infrastructure.locking import FileLock
from chef.infrastructure.paths import same_path
from chef.roles import bindings
from chef.workers import backends, config_cli, policy, preflight, role_settings


def state_directory(project):
    identity = os.path.normcase(os.path.realpath(project)).encode("utf-8")
    return user_config.path().parent / "health" / hashlib.sha256(identity).hexdigest()[:24]


def public(result):
    return {key: value for key, value in result.items() if not key.startswith("_")}


def watch(paths):
    result = {}
    for value in paths:
        path = Path(value).absolute()
        if path.is_dir():
            if any(part.is_symlink() or getattr(part, "is_junction", lambda: False)() for part in (path, *path.parents)):
                raise ValueError("watched directory cannot be a symbolic link")
            result[str(path)] = {"entries": sorted(item.name for item in path.iterdir())}
            continue
        data = managed.snapshot(path)
        result[str(path)] = None if data is None else managed.digest(data)
    return result


def current_watch(values):
    if not isinstance(values, dict) or not values:
        return False
    try:
        return watch(values) == values
    except (OSError, ValueError):
        return False


def provider_specs(adapter):
    settings = adapter.get("health", {})
    if not isinstance(settings, dict) or set(settings) - {"providers"}:
        raise ValueError("health accepts an optional providers array")
    providers = settings.get("providers", [])
    if not isinstance(providers, list):
        raise ValueError("health.providers must be an array")
    seen = set()
    for item in providers:
        if (not isinstance(item, dict) or set(item) - {"id", "command", "timeoutSeconds"}
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", str(item.get("id", "")))
                or item["id"] in seen):
            raise ValueError("health providers need unique stable IDs")
        command = item.get("command")
        if (not isinstance(command, list) or not command
                or any(not isinstance(value, str) or not value or "\x00" in value for value in command)
                or not os.path.isabs(command[0])):
            raise ValueError("health provider command must start with an absolute executable")
        timeout = item.get("timeoutSeconds", 60)
        if type(timeout) is not int or not 1 <= timeout <= 300:
            raise ValueError("health provider timeout must be 1..300 seconds")
        seen.add(item["id"])
    return providers


@contextlib.contextmanager
def maintenance_lock(project, runtime, supplied=None):
    if supplied:
        yield supplied
        return
    from chef.guards.slot_binding import read_slot_binding

    binding = read_slot_binding(project)
    if binding.get("slot") and binding.get("project"):
        from chef.slots.configuration import Config

        located = configuration.locate(binding["project"], runtime)
        config = Config(located, configuration.read_adapter(located.adapter_path, runtime), runtime)
        if not same_path(config.slot_path(binding["slot"]), project):
            raise managed.Conflict("health slot identity differs from the canonical manager")
        path = config.slot_lock_path(binding["slot"])
        with FileLock(path, "slot health", timeout=5):
            yield {"slotLockPath": path, "slotLockOwnerPid": os.getpid(), "slot": binding["slot"]}
    else:
        with FileLock(str(state_directory(project) / "project.lock"), "project health", timeout=5):
            yield {}


def provider(spec, project, runtime, *, repair, context):
    directory = state_directory(project) / "providers"
    cached = directory / (spec["id"] + ".json")
    identity = managed.digest(managed.json_bytes(spec))
    try:
        previous = json.loads(managed.snapshot(cached) or b"{}")
    except (ValueError, TypeError):
        previous = {}
    if isinstance(previous, dict):
        if previous.get("identity") == identity and previous.get("runtime") == runtime and current_watch(previous.get("watch")):
            return {**previous["result"], "cached": True}
    value = invoke_provider(spec, project, runtime, "inspect", context)
    if repair and value["status"] == "stale":
        root = Path(os.environ.get("CHEF_WORKERS_HOME") or Path.home() / ".chef/workers")
        with FileLock(str(root / "registry.lock"), "health worker barrier", timeout=5):
            if busy(project):
                return {**value, "status": "busy", "reason": "generated state is in use by a worker"}
            value = invoke_provider(spec, project, runtime, "repair", context)
    if value["status"] in ("healthy", "repaired") and repair:
        paths = value.get("watch")
        if not isinstance(paths, list) or not paths or any(not isinstance(path, str) or not os.path.isabs(path) for path in paths):
            raise ValueError("healthy provider must declare absolute watched input/output paths")
        from chef.infrastructure.storage import atomic_write_json

        stable = {**value, "status": "healthy", "rolesChanged": False}
        atomic_write_json(cached, {"identity": identity, "runtime": runtime, "watch": watch(paths), "result": stable},
                          create_parents=True, durable=True)
    return value


def busy(project):
    """Read only the compact index, and only before a stale bundle is repaired."""
    path = Path(os.environ.get("CHEF_WORKERS_HOME") or Path.home() / ".chef/workers") / "registry.json"
    value = json.loads(managed.snapshot(path) or b'{"jobs": {}}')
    jobs = value.get("jobs")
    if not isinstance(jobs, dict):
        raise ValueError("invalid worker registry during health maintenance")
    from chef.guards import mission

    owners = {}
    for job in jobs.values():
        request = job.get("request", {})
        if job.get("status") not in ("reserved", "running", "needs-inspection") or not same_path(request.get("project", ""), project):
            continue
        runtime = request.get("ownerRuntime")
        if runtime not in bindings.RUNTIMES or not request.get("mission") or not request.get("ownerSession"):
            return True  # An incomplete old record cannot prove that its authority ended.
        if runtime not in owners:
            try:
                located = configuration.locate(project, runtime)
                adapter = configuration.read_adapter(located.adapter_path, runtime)
                owners[runtime] = mission.read_active(mission.state_dir_of(project, adapter))
            except (OSError, ValueError, RuntimeError):
                return True
        active = owners[runtime]
        if active.corrupt:
            return True
        # Worker hooks fence every tool call against this same ACTIVE identity.
        # Historical reservations remain collectible records, not live leases.
        fenced = (active.id != request["mission"] or active.session != request["ownerSession"]
                  or active.runtime not in ("", runtime))
        if not fenced:
            return True
    return False


def invoke_provider(spec, project, runtime, action, context):
    payload = {"schema": 1, "action": action, "project": os.path.abspath(project),
               "runtime": runtime, "lockContext": context}
    result = subprocess.run(spec["command"], input=json.dumps(payload), capture_output=True,
                            text=True, encoding="utf-8", cwd=project, timeout=spec.get("timeoutSeconds", 60))
    if result.returncode or len(result.stdout) > 1024 * 1024:
        raise ValueError("health provider failed: " + spec["id"] + ": " + result.stderr[-1600:])
    value = json.loads(result.stdout)
    if (not isinstance(value, dict) or value.get("schema") != 1 or value.get("project") != os.path.abspath(project)
            or value.get("status") not in ("healthy", "repaired", "stale", "conflict", "busy", "reload-required")):
        raise ValueError("invalid health provider response: " + spec["id"])
    return value


def compile_roles(adapter, project, prepared, owner_runtime, roles=None, stage="initial", request=None):
    adapter = bindings.request_adapter(adapter, request)
    outputs, projections, source_paths = {}, {}, {}
    targets = {}
    for logical in bindings.ROLES if roles is None else roles:
        resolved = policy.resolve(request or {}, adapter.get("workers", {}), owner_runtime=owner_runtime,
                                  role=logical, global_workers=prepared[0][1])
        selected = ({resolved["profiles"][name]["runtime"] for name in resolved["allowedProfiles"]}
                    if "profiles" in resolved else resolved["allowedRuntimes"])
        for runtime in selected:
            targets.setdefault(runtime, []).append(logical)
    for runtime, roles in targets.items():
        projections[runtime] = {}
        try:
            settings = bindings.settings(adapter, project, runtimes=(runtime,))
        except (ValueError, TypeError):
            continue
        for logical in roles:
            actual = bindings.project_role(logical, settings)
            try:
                path, _ = backends.definition_path(runtime, logical, settings)
                raw = managed.snapshot(path)
                if raw is None:
                    raise ValueError("role source disappeared")
                original = raw.decode("utf-8").replace("\r\n", "\n")
                backends.parse_definition(runtime, original)
            except (OSError, ValueError, KeyError, TypeError):
                continue  # Effective routing determines whether this definition is required.
            config = role_settings.resolve(runtime, logical, prepared=prepared, stage=stage)
            content = config_cli.render(runtime, original, config).encode("utf-8")
            extension = ".toml" if runtime == "codex" else ".md"
            key = managed.digest((str(path) + "\0").encode() + content)
            target = state_directory(project) / "roles" / runtime / (key + extension)
            outputs[target] = content
            projections[runtime][logical] = str(target)
            source_paths[path] = raw
    return outputs, projections, source_paths


def run(project, runtime, *, adapter=None, repair=False, lock_context=None, providers=True, prepared=None,
        materialize=True, roles=None, stage="initial", request=None):
    """Repair only declared generated state; no mission markers or approvals are changed."""
    located = None
    if adapter is None:
        located = configuration.locate(project, runtime)
        project = located.project
        adapter = configuration.read_adapter(located.adapter_path, runtime)
    project = os.path.abspath(project)
    prepared = prepared if prepared is not None else role_settings.layers()
    result = {"schema": 1, "project": project, "runtime": runtime, "scope": "configuration",
              "executionChecked": False, "providers": [], "reloadRequired": False}
    context = maintenance_lock(project, runtime, lock_context) if repair else contextlib.nullcontext({})
    if runtime in bindings.RUNTIMES:
        for role in roles or bindings.ROLES:
            policy.resolve(request or {}, adapter.get("workers", {}), owner_runtime=runtime,
                           role=role, global_workers=prepared[0][1])
    with context as held:
        for spec in provider_specs(adapter) if providers else ():
            value = provider(spec, project, runtime, repair=repair, context=held)
            result["providers"].append(value)
            if value["status"] not in ("healthy", "repaired"):
                return {**result, "status": value["status"]}
        session = (request or {}).get("ownerSession")
        reload_path = state_directory(project) / ("reload-" + runtime + ".json")
        if session and repair and any(item.get("rolesChanged") for item in result["providers"]):
            from chef.infrastructure.storage import atomic_write_json

            atomic_write_json(reload_path, {"session": session}, create_parents=True, durable=True)
        pending = json.loads(managed.snapshot(reload_path) or b"{}")
        result["reloadRequired"] = bool(session and (pending.get("session") == session or any(
            session in item.get("reloadSessions", {}).get(runtime, []) for item in result["providers"])))
        if result["providers"]:
            fresh = configuration.locate(project, runtime)
            if not same_path(fresh.project, project):
                raise managed.Conflict("provider changed the selected project identity")
            adapter = configuration.read_adapter(fresh.adapter_path, runtime)
            result["_adapter"] = adapter
        rows = preflight.inspect(adapter, runtime, project=project, global_workers=prepared[0][1], roles=roles,
                                 request=request) if runtime in bindings.RUNTIMES else []
        if runtime == "hermes":
            from chef.runtimes.hermes import contracts, workers

            settings = adapter.get("workers", {})
            backend = workers.backend_for(adapter)
            if backend == "hermes":
                contracts.ReadSources(settings.get("readOnlySources"))
            elif backend == "codex":
                workers.extra_arguments(adapter)
            if backend == "hermes" and (settings.get("roleContracts") or settings.get("readOnlySources")):
                contracts.preflight(settings, project, workers.permitted_roles(adapter, backend))
        result["checks"] = rows
        if not materialize or runtime == "hermes":
            result["status"] = "conflict" if any(row["level"] == "FAIL" for row in rows) else "healthy"
            return result
        global_bytes = managed.snapshot(user_config.path())
        if global_bytes is None or json.loads(global_bytes).get("workers", {}) != prepared[0][1]:
            raise managed.Conflict("global configuration changed before role compilation")
        outputs, projections, expected = compile_roles(adapter, project, prepared, runtime, roles, stage, request)
        expected[user_config.path()] = global_bytes
        rows = preflight.inspect(adapter, runtime, project=project, global_workers=prepared[0][1], roles=roles, request=request)
        result["checks"] = rows
        failures = [row for row in rows if row["level"] == "FAIL"]
        scope = managed.digest(managed.json_bytes([runtime, sorted(roles or bindings.ROLES), stage]))[:16]
        generation = managed.reconcile(state_directory(project) / "generations" / scope, "chef-roles-v1", outputs,
                                       repair=repair and not failures, regenerate=outputs, expected=expected)
        result["generation"] = public(generation)
        result["roleDefinitions"] = projections
        result["sourceDefinitions"] = adapter.get("workers", {}).get("roleDefinitions", {})
        result["status"] = "conflict" if failures or generation["conflicts"] else generation["status"]
        return result
