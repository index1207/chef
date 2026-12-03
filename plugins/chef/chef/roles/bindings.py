"""Normalize existing role declarations without requiring a project generator."""

import copy
import os
import re
import sys
from pathlib import Path

from chef.guards.slot_binding import read_slot_binding
from chef.infrastructure.paths import same_path
from chef.locations import PLUGIN_ROOT
from chef.roles import contracts


ALIASES = {"research": "researcher", "implement": "dev-medium", "implementSmall": "dev-small",
           "verify": "verifier", "review": "code-reviewer", "reviewSmall": "reviewer-small", "audit": "code-reviewer"}
ROLES = ("researcher", "dev-small", "dev-medium", "verifier", "code-reviewer", "reviewer-small")
RUNTIMES = ("claude", "grok", "codex")
ROLE_KEYS = {logical: next(key for key, value in ALIASES.items() if value == logical) for logical in ROLES}
VARIABLE = re.compile(r"\{(\w+)\}")


def role_name(role):
    role = role.removeprefix("chef:")
    return ALIASES.get(role, role)


def project_role(role, settings):
    roles = settings.get("projectRoles", {})
    if not isinstance(roles, dict):
        raise ValueError("project roles must be an object")
    actual = next((roles[key] for key, logical in ALIASES.items()
                   if logical == role_name(role) and key in roles), "chef:" + role_name(role))
    if not isinstance(actual, str) or not actual.strip():
        raise ValueError("worker role name must be nonempty text")
    return actual


def request_adapter(adapter, request=None):
    adapter = contracts.request_adapter(adapter, request or {})
    if not request or "actualRole" not in request:
        return adapter
    role = role_name(request["role"])
    return {**adapter, "roles": {**adapter.get("roles", {}), ROLE_KEYS[role]: request["actualRole"]}}


def values(adapter, project, supplied=None):
    result = {key: str(value) for key, value in adapter.get("vars", {}).items()}
    if project:
        project = os.path.abspath(project)
        binding = read_slot_binding(project)
        result.update(slot=project, main=result.get("main") or binding.get("project") or project,
                      python=sys.executable, plugin=str(PLUGIN_ROOT))
        if binding.get("slot"):
            result["name"] = binding["slot"]
            client = adapter.get("slots", {}).get("client")
            if isinstance(client, str):
                result["client"] = client.replace("{name}", binding["slot"])
    if supplied is not None:
        result.update(supplied)
    return result


def expand_path(value, variables):
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("role definition must be a nonempty path")
    missing = sorted(set(VARIABLE.findall(value)) - set(variables))
    if missing:
        raise ValueError("role definition needs launch context: " + ", ".join(missing))
    path = VARIABLE.sub(lambda match: str(variables[match.group(1)]), value)
    if not os.path.isabs(path):
        raise ValueError("role definition must expand to an absolute path")
    return os.path.normpath(path)


def settings(adapter, project=None, *, variables=None, runtimes=RUNTIMES, all_native=False):
    """One source map for native launch, backend dispatch and static inspection."""
    workers = adapter.get("workers", {})
    if not isinstance(workers, dict):
        raise ValueError("workers must be an object")
    result = copy.deepcopy(workers)
    result["projectRoles"] = dict(adapter.get("roles", {}))
    definitions = copy.deepcopy(workers.get("roleDefinitions", {}))
    if not isinstance(definitions, dict):
        raise ValueError("workers.roleDefinitions must be an object")
    entries = adapter.get("slots", {}).get("codexAgentConfigs", {}) if "codex" in runtimes else {}
    if not isinstance(entries, dict):
        raise ValueError("slots.codexAgentConfigs must be an object")
    context = values(adapter, project, variables)
    task_roles = {role for contract in contracts.task_contracts(adapter).values()
                  for role in contract.get("roles", {}).values()}
    selected_aliases = set(result["projectRoles"].values()) | task_roles | {"chef:" + role for role in ROLES}
    for alias, entry in entries.items():
        if not all_native and alias not in selected_aliases:
            continue
        if not isinstance(entry, dict) or set(entry) != {"configFile", "description"}:
            raise ValueError("native role declarations require configFile and description")
        path = expand_path(entry["configFile"], context)
        target = definitions.setdefault("codex", {})
        if not isinstance(target, dict):
            raise ValueError("Codex role definitions must be an object")
        key = alias.removeprefix("chef:")
        if key in target and not same_path(target[key], path):
            raise ValueError("native and worker role definitions conflict: " + alias)
        target[key] = path
    result["roleDefinitions"] = definitions
    return result


def native_entries(adapter, project, *, variables=None):
    resolved = settings(adapter, project, variables=variables, runtimes=("codex",), all_native=True)
    declared = adapter.get("slots", {}).get("codexAgentConfigs", {})
    selected = dict(declared)
    task_roles = [role for contract in contracts.task_contracts(adapter).values()
                  for role in contract.get("roles", {}).values()]
    for alias in [*resolved["projectRoles"].values(), *task_roles]:
        if alias.removeprefix("chef:") in resolved["roleDefinitions"].get("codex", {}):
            selected.setdefault(alias, {"description": "Project role " + alias})
    return [(alias, resolved["roleDefinitions"]["codex"][alias.removeprefix("chef:")], entry["description"])
            for alias, entry in selected.items()]
