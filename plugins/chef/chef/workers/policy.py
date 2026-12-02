"""Resolve service boundaries before availability checks or worker admission."""

import os

from chef.infrastructure import user_config
from chef.workers.routing import ROLES, RUNTIMES
from chef.workers import profiles

MODES = ("auto", "native", *RUNTIMES)


def resolve(request, settings, *, owner_runtime, role, global_workers=None):
    if global_workers is None:
        global_workers = user_config.read().get("workers", {})
    if not isinstance(global_workers, dict):
        raise ValueError("global workers must be an object")
    layers = (global_workers, settings, request)
    if "profiles" in settings or "profiles" in request:
        raise ValueError("register workers.profiles only in the private user configuration")
    definitions = profiles.catalog(global_workers["profiles"]) if "profiles" in global_workers else None
    mode = request.get("mode", os.environ.get("CHEF_WORKERS_MODE",
                       settings.get("mode", global_workers.get("mode", "auto"))))
    if not isinstance(mode, str) or mode not in MODES:
        raise ValueError("worker mode must be auto, native, claude, codex or grok")
    runtimes = list(RUNTIMES)
    rules = {}
    for layer in layers:
        if "runtimes" in layer:
            runtimes = layer["runtimes"]
        if "roleRouting" in layer:
            if not isinstance(layer["roleRouting"], dict):
                raise ValueError("workers.roleRouting must be an object")
            rules.update(layer["roleRouting"])
    if (not isinstance(runtimes, list) or not runtimes
            or any(not isinstance(item, str) or item not in RUNTIMES for item in runtimes)
            or len(set(runtimes)) != len(runtimes)):
        raise ValueError("workers.runtimes must be a nonempty array of unique claude, codex or grok names")
    for name, rule in rules.items():
        if name not in ROLES:
            raise ValueError(f"unsupported workers.roleRouting role: {name}")
        if (not isinstance(rule, dict) or "runtime" not in rule or set(rule) - {"runtime", "profile", "allowedProfiles"}
                or not isinstance(rule["runtime"], str) or rule["runtime"] not in ("auto", *RUNTIMES)):
            raise ValueError(f"workers.roleRouting.{name} requires runtime auto, claude, codex or grok")
        if rule["runtime"] != "auto" and rule["runtime"] not in runtimes:
            raise ValueError(f"workers.roleRouting.{name} conflicts with workers.runtimes")
        if definitions is not None:
            if "allowedProfiles" in rule:
                profiles.names(rule["allowedProfiles"], definitions, "roleRouting.allowedProfiles")
            selected = rule.get("profile", "auto")
            if not isinstance(selected, str) or selected != "auto" and selected not in definitions:
                raise ValueError("roleRouting.profile must name a registered profile or auto")
            if selected != "auto" and rule["runtime"] not in ("auto", definitions[selected]["runtime"]):
                raise ValueError("roleRouting profile conflicts with its runtime")
        elif "profile" in rule or "allowedProfiles" in rule:
            raise ValueError("profile routing requires registered workers.profiles")
    fixed = owner_runtime if mode == "native" else mode
    allowed = list(runtimes)
    if mode != "auto":
        if fixed not in runtimes:
            raise ValueError("worker mode conflicts with workers.runtimes")
        if any(rule["runtime"] not in ("auto", fixed) for rule in rules.values()):
            raise ValueError("worker mode conflicts with workers.roleRouting")
        allowed = [fixed]
    pinned = rules.get(role, {}).get("runtime", "auto")
    if pinned != "auto":
        allowed = [pinned]
    result = {"mode": mode, "runtimes": list(runtimes),
              "roleRouting": rules, "allowedRuntimes": allowed}
    if definitions is None:
        if any("allowedProfiles" in layer or "profile" in layer for layer in layers):
            raise ValueError("profile routing requires registered workers.profiles")
        return result
    permitted = set(definitions)
    for layer in layers:
        if "allowedProfiles" in layer:
            permitted.intersection_update(profiles.names(layer["allowedProfiles"], definitions, "allowedProfiles"))
    rule = rules.get(role, {})
    if "allowedProfiles" in rule:
        permitted.intersection_update(rule["allowedProfiles"])
    selected = request.get("profile", rule.get("profile", "auto"))
    if not isinstance(selected, str) or selected != "auto" and selected not in definitions:
        raise ValueError("profile must name a registered profile or auto")
    permitted = {name for name in permitted if definitions[name]["runtime"] in allowed}
    if selected != "auto":
        if selected not in permitted:
            raise ValueError("pinned profile conflicts with allowed runtimes or profiles")
        permitted = {selected}
    if mode == "native":
        permitted = {name for name in permitted if profiles.accounts.native(definitions[name])}
    if not permitted:
        raise ValueError("no profiles satisfy the worker routing policy")
    result.update(profiles=definitions, allowedProfiles=[name for name in definitions if name in permitted])
    return result
