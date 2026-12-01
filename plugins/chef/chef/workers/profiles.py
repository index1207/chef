"""User-owned account registration and immutable dispatch-time bindings."""

import re

from chef.runtimes import accounts

RUNTIMES = tuple(accounts.HOME_VARIABLES)


def catalog(definitions):
    if not isinstance(definitions, dict) or not definitions:
        raise ValueError("workers.profiles must be a nonempty object")
    result = {}
    for name, row in definitions.items():
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", name):
            raise ValueError("worker profile IDs must be simple stable names")
        if (not isinstance(row, dict) or set(row) - {"runtime", "profileDir", "priority"}
                or row.get("runtime") not in RUNTIMES):
            raise ValueError(f"workers.profiles.{name} requires a supported runtime")
        priority = row.get("priority", 100)
        if type(priority) is not int or not 0 <= priority <= 1000000:
            raise ValueError("worker profile priority must be an integer in 0..1000000")
        if "profileDir" in row and row["profileDir"] is None:
            raise ValueError("omit profileDir to use the current default login")
        result[name] = {**accounts.binding(row["runtime"], row.get("profileDir")), "priority": priority}
    # A configured Claude account must not remove an otherwise eligible Codex
    # or Grok default. A runtime's explicit registrations replace its default.
    for runtime in RUNTIMES:
        if not any(row["runtime"] == runtime for row in result.values()):
            name = runtime + "-default"
            if name in result:
                raise ValueError("profile ID conflicts with an implicit default profile")
            result[name] = {**accounts.binding(runtime), "priority": 100}
    return result


def names(value, definitions, label):
    if (not isinstance(value, list) or not value or any(not isinstance(name, str) or name not in definitions
                                                     for name in value) or len(set(value)) != len(value)):
        raise ValueError(f"{label} must list unique registered profiles")
    return value


def is_native(route, request, owner):
    if request.get("managedExecution"):
        return False
    return route.get("native", route["runtime"] == owner["runtime"])
