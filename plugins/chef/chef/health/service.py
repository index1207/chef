"""Project health using shared role bindings and optional declared providers."""

import contextlib
import hashlib
import json
import os
import re
import sys
from pathlib import Path

from chef.health import managed
from chef.infrastructure import cli_process, configuration, extension_host, user_config
from chef.infrastructure.fingerprints import execution_digest
from chef.infrastructure.locking import FileLock, thread_lock_of
from chef.infrastructure.paths import same_literal_path, same_path
from chef.infrastructure.python import running_executable
from chef.roles import bindings
from chef.workers import admission, backends, config_cli, policy, preflight, role_settings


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
        if (not isinstance(item, dict) or set(item) - {"id", "command", "extension", "timeoutSeconds"}
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", str(item.get("id", "")))
                or item["id"] in seen):
            raise ValueError("health providers need unique stable IDs")
        command = extension_host.resolve(item, legacy_key="command")
        if (not isinstance(command, list) or not command
                or any(not isinstance(value, str) or "\x00" in value
                       or (not value and "extension" not in item) for value in command)
                or not os.path.isabs(command[0])):
            raise ValueError("health provider command must start with an absolute executable")
        timeout = item.get("timeoutSeconds", 60)
        if type(timeout) is not int or not 1 <= timeout <= 300:
            raise ValueError("health provider timeout must be 1..300 seconds")
        seen.add(item["id"])
    return providers


def provider_identity(spec):
    """Bind cached results to registration, extension code and the current host."""
    if "extension" not in spec:
        return managed.digest(managed.json_bytes(spec))
    command = extension_host.resolve(spec, legacy_key="command")
    declaration = extension_host.validate_declaration(spec["extension"])
    executable = running_executable() if same_literal_path(command[0], sys.executable) else Path(command[0]).resolve(strict=True)
    paths = [Path(declaration["entrypoint"]), executable,
             (extension_host.PLUGIN_ROOT / "extension_host.py").resolve(strict=True)]
    authority = watch(map(str, paths))
    if any(value is None for value in authority.values()):
        raise ValueError("health provider execution authority is missing")
    return managed.digest(managed.json_bytes({"registration": spec, "command": command,
                                              "authority": authority, "implementation": execution_digest()}))


def maintenance_identity(project, runtime, *, manager_project=None, slot_name=None):
    from chef.guards.slot_binding import read_slot_binding

    binding = read_slot_binding(project)
    if not binding and manager_project and slot_name:
        binding = {"project": manager_project, "slot": slot_name}
    if binding.get("slot") and binding.get("project"):
        from chef.slots.configuration import Config

        located = configuration.locate(binding["project"], runtime)
        config = Config(located, configuration.read_adapter(located.adapter_path, runtime), runtime)
        if not same_path(config.slot_path(binding["slot"]), project):
            raise managed.Conflict("health slot identity differs from the canonical manager")
        return config.slot_lock_path(binding["slot"]), binding["slot"]
    return str(state_directory(project) / "project.lock"), ""


@contextlib.contextmanager
def maintenance_lock(project, runtime, supplied=None):
    path, slot = maintenance_identity(project, runtime,
                                     manager_project=supplied.get("managerProject") if isinstance(supplied, dict) else None,
                                     slot_name=supplied.get("slot") if isinstance(supplied, dict) else None)
    if supplied is not None:
        selected = supplied.get("slotLockPath") if isinstance(supplied, dict) else None
        pid = supplied.get("slotLockOwnerPid") if isinstance(supplied, dict) else None
        if (not isinstance(selected, str) or not os.path.isabs(selected) or not same_path(selected, path)
                or pid != os.getpid() or not thread_lock_of(path).locked()
                or FileLock(path, "slot health").read_pid() != pid):
            raise managed.Conflict("health requires an active canonical maintenance lock")
        yield supplied
        return
    with FileLock(path, "slot health" if slot else "project health", timeout=5):
        yield {"slotLockPath": path, "slotLockOwnerPid": os.getpid(), "slot": slot}


def provider(spec, project, runtime, *, repair, context, admission_context=None, workers_root=None):
    # Inspect may execute an extension process too. Its execution protection
    # metadata is separate from configuration, generated outputs and caches.
    with admission.lease(project, workers_root, supplied=admission_context) as admitted:
        return _provider(spec, project, runtime, repair=repair, context=context,
                         admission_context=admitted, workers_root=workers_root)


def _call_provider(spec, project, runtime, action, context, admitted):
    name = spec["id"] + ":" + action
    with admission.operation(project, name, supplied=admitted):
        return invoke_provider(spec, project, runtime, action, context)


def _provider(spec, project, runtime, *, repair, context, admission_context=None, workers_root=None):
    directory = state_directory(project) / "providers"
    cached = directory / (spec["id"] + ".json")
    identity = provider_identity(spec)
    try:
        previous = json.loads(managed.snapshot(cached) or b"{}")
    except (ValueError, TypeError):
        previous = {}
    if isinstance(previous, dict):
        if (previous.get("identity") == identity and previous.get("runtime") == runtime
                and isinstance(previous.get("result"), dict)
                and previous.get("result", {}).get("cacheable") is not False and current_watch(previous.get("watch"))):
            return {**previous["result"], "cached": True}
    value = _call_provider(spec, project, runtime, "inspect", context, admission_context)
    if repair and value["status"] == "stale":
        # Slow provider work must never own the all-project worker registry.
        # Dispatch uses this same physical-workspace lease before reserving.
        with admission.lease(project, workers_root, supplied=admission_context):
            if busy(project, workers_root):
                return {**value, "status": "busy", "reason": "generated state is in use by a worker"}
            value = _call_provider(spec, project, runtime, "repair", context, admission_context)
    if provider_identity(spec) != identity:
        raise ValueError("health provider execution authority changed during check")
    if value["status"] in ("healthy", "repaired") and repair and value.get("cacheable") is not False:
        paths = value.get("watch")
        if not isinstance(paths, list) or not paths or any(not isinstance(path, str) or not os.path.isabs(path) for path in paths):
            raise ValueError("healthy provider must declare absolute watched input/output paths")
        from chef.infrastructure.storage import atomic_write_json

        stable = {**value, "status": "healthy", "rolesChanged": False}
        atomic_write_json(cached, {"identity": identity, "runtime": runtime, "watch": watch(paths), "result": stable},
                          create_parents=True, durable=True)
    return value


def busy(project, workers_root=None):
    """Read only the compact index, and only before a stale bundle is repaired."""
    return admission.activity_busy(project) or any(_store_busy(project, root, required=required)
               for root, required in admission.known_stores(project, workers_root).items())


def _store_busy(project, workers_root, *, required):
    path = Path(workers_root) / "registry.json"
    raw = managed.snapshot(path)
    if required and raw is None:
        raise ValueError("bound worker registry is missing; inspect its interrupted or removed state: " + str(path))
    value = json.loads(raw if raw is not None else b'{"jobs": {}}')
    jobs = value.get("jobs") if isinstance(value, dict) else None
    if not isinstance(jobs, dict):
        raise ValueError("invalid worker registry during health maintenance")
    from chef.guards import mission

    owners = {}
    for job in jobs.values():
        if (not isinstance(job, dict) or not isinstance(job.get("request"), dict)
                or job.get("status") not in ("reserved", "running", "needs-inspection", "completed", "failed", "cancelled")):
            raise ValueError("invalid worker registry job during health maintenance")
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
    command = extension_host.resolve(spec, legacy_key="command")
    result = cli_process.run(command, json.dumps(payload), cwd=project,
                             env=os.environ.copy(), timeout=spec.get("timeoutSeconds", 60))
    if result.returncode or len(result.stdout) > 1024 * 1024:
        raise ValueError("health provider failed: " + spec["id"] + ": " + result.stderr[-1600:])
    value = json.loads(result.stdout)
    if (not isinstance(value, dict) or value.get("schema") != 1 or value.get("project") != os.path.abspath(project)
            or value.get("status") not in ("healthy", "repaired", "stale", "conflict", "busy", "reload-required")
            or ("cacheable" in value and type(value["cacheable"]) is not bool)):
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


def run(project, runtime, *, adapter=None, repair=False, lock_context=None, admission_context=None,
        workers_root=None, providers=True, prepared=None, materialize=True, roles=None,
        stage="initial", request=None):
    """Repair only declared generated state; no mission markers or approvals are changed."""
    located = None
    if adapter is None:
        located = configuration.locate(project, runtime)
        project = located.project
        adapter = configuration.read_adapter(located.adapter_path, runtime)
    project = os.path.abspath(project)
    if not repair:
        admission.check_uncertain(project)
    prepared = prepared if prepared is not None else role_settings.layers()
    result = {"schema": 1, "project": project, "runtime": runtime, "scope": "configuration",
              "executionChecked": False, "providers": [], "reloadRequired": False}
    context = maintenance_lock(project, runtime, lock_context) if repair else contextlib.nullcontext({})
    if runtime in bindings.RUNTIMES:
        for role in roles or bindings.ROLES:
            policy.resolve(request or {}, adapter.get("workers", {}), owner_runtime=runtime,
                           role=role, global_workers=prepared[0][1])
    lease = admission.lease(project, workers_root, supplied=admission_context) if repair else contextlib.nullcontext(None)
    with context as held, lease as admitted:
        for spec in provider_specs(adapter) if providers else ():
            value = provider(spec, project, runtime, repair=repair, context=held,
                             admission_context=admitted, workers_root=workers_root)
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
        generation_directory = state_directory(project) / "generations" / scope
        replaces_existing = any(managed.snapshot(path) not in (None, desired) for path, desired in outputs.items())
        if (repair and not failures and (replaces_existing or (generation_directory / "transaction.json").exists())
                and busy(project, workers_root)):
            return {**result, "status": "busy", "reason": "compiled role state is in use by a worker"}
        generation = managed.reconcile(generation_directory, "chef-roles-v1", outputs,
                                       repair=repair and not failures, regenerate=outputs, expected=expected)
        result["generation"] = public(generation)
        result["roleDefinitions"] = projections
        result["sourceDefinitions"] = adapter.get("workers", {}).get("roleDefinitions", {})
        result["status"] = "conflict" if failures or generation["conflicts"] else generation["status"]
        # A submitted request freezes its global preferences. Watch compiled
        # artifacts and their definitions, not later preference edits.
        watched = [str(path) for path in expected if path != user_config.path()]
        watched.extend(str(path) for path in outputs)
        for item in result["providers"]:
            watched.extend(item.get("watch", []))
        result["_watch"] = watch(dict.fromkeys(watched)) if watched else {}
        return result
