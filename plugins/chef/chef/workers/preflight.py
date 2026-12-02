"""Static role definition checks using the dispatcher's effective routing policy.

This does not authenticate accounts, inspect a running host, or dispatch work.
Project-specific generators and repair authorities are outside this module.
"""

from chef.guards import subagents
from chef.infrastructure import user_config
from chef.workers import backends, policy


def definition(runtime, role, settings):
    path, _ = backends.definition_path(runtime, role, settings)
    body = backends.read_definition(runtime, path)["instructions"]
    if not isinstance(body, str) or not body.strip() or "\x00" in body:
        raise ValueError("worker role instructions must be nonempty text")
    return str(path)


def inspect(adapter, owner_runtime, *, project=None, global_workers=None, roles=None, request=None):
    """Report required routes separately from unused definitions in one config snapshot."""
    if global_workers is None:
        global_workers = user_config.read().get("workers", {})
    adapter = backends.bindings.request_adapter(adapter, request)
    workers = adapter.get("workers", {})
    if not isinstance(workers, dict):
        raise ValueError("workers must be an object")
    settings = {**workers, "projectRoles": adapter.get("roles", {})}
    definitions = settings.get("roleDefinitions", {})
    if not isinstance(definitions, dict):
        raise ValueError("workers.roleDefinitions must be an object")
    patterns, problem = subagents.allow_patterns(adapter)
    if problem:
        raise ValueError(problem)
    rows, checked, active = [], set(), set()
    for role in backends.ROLES if roles is None else roles:
        actual = backends.project_role(role, settings)
        if patterns is not None and not subagents.allows(patterns, actual):
            rows.append({"level": "OK", "text": actual + ": excluded by agents.allow; definitions not checked"})
            continue
        resolved = policy.resolve(request or {}, workers, owner_runtime=owner_runtime, role=role, global_workers=global_workers)
        if "profiles" in resolved:
            targets = list(dict.fromkeys(resolved["profiles"][name]["runtime"] for name in resolved["allowedProfiles"]))
        else:
            targets = resolved["allowedRuntimes"]
        active.update(targets)
        successes, failures = [], []
        for runtime in targets:
            checked.add((runtime, actual.removeprefix("chef:")))
            try:
                selected = backends.bindings.settings(adapter, project, runtimes=(runtime,))
                successes.append(runtime + ": " + definition(runtime, role, selected))
            except (OSError, ValueError, KeyError, TypeError) as error:
                failures.append(runtime + ": " + str(error))
        native_unknown = (not successes and owner_runtime in targets and "profiles" not in resolved
                          and backends.native_observation_supported(actual))
        if native_unknown:
            failures.append("native role registration/settings require observation from the running host")
        level = "FAIL" if not successes and not native_unknown else "WARN" if failures else "OK"
        rows.append({"level": level, "text": actual + ": " + "; ".join(successes + failures)})
    if roles is not None:
        return rows
    for runtime, roles in definitions.items():
        if runtime not in active:
            rows.append({"level": "OK", "text": runtime + ": not selected by effective routing; definitions not checked"})
            continue
        if not isinstance(roles, dict):
            continue  # Required roles already report the shared resolver's error.
        for alias in roles:
            if (runtime, alias) in checked:
                continue
            try:
                if isinstance(alias, str) and alias.startswith("chef:"):
                    raise ValueError("definition keys use the name without the chef: prefix")
                path = definition(runtime, "researcher", {**settings, "projectRoles": {"research": alias}})
                rows.append({"level": "OK", "text": runtime + "/" + str(alias) + ": unused definition: " + path})
            except (OSError, ValueError, KeyError, TypeError) as error:
                rows.append({"level": "WARN", "text": runtime + "/" + str(alias) + ": unused definition: " + str(error)})
    return rows
