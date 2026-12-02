"""The global file is the sole model authority; templates only initialize it."""

import copy
import json

from chef.infrastructure import user_config
from chef.locations import PLUGIN_ROOT

RUNTIMES = ("claude", "codex", "grok")
ROLES = ("researcher", "dev-small", "dev-medium", "verifier", "code-reviewer", "reviewer-small")
STAGES = ("initial", "followup", "escalated")
EFFORTS = {
    "claude": {"inherit", "low", "medium", "high", "max"},
    "codex": {"inherit", "none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"},
    "grok": {"inherit", "low", "medium", "high"},
}


def template_path():
    return PLUGIN_ROOT / "templates/user-config.json"


def validate(workers):
    if not isinstance(workers, dict):
        raise ValueError("workers must be an object")
    for runtime in RUNTIMES:
        name = runtime + "Roles"
        if name not in workers:
            continue
        roles = workers[name]
        if not isinstance(roles, dict) or set(roles) - set(ROLES):
            raise ValueError(f"workers.{name} must map canonical Chef role names to settings")
        for role, config in roles.items():
            validate_role(runtime, config, f"workers.{name}.{role}")
    return workers


def validate_role(runtime, config, label, *, stage=False):
    if not isinstance(config, dict) or set(config) - ({"model", "effort"} if stage else {"model", "effort", "stages"}):
        raise ValueError(f"{label} accepts model, effort and optional stages only")
    for name in ("model", "effort"):
        if name in config:
            value = config[name]
            if (not isinstance(value, str) or not value.strip() or value != value.strip()
                    or any(char in value for char in "\x00\r\n")):
                raise ValueError(f"{label}.{name} must be a nonempty single-line string")
            if name == "effort" and value not in EFFORTS[runtime]:
                raise ValueError(f"{label}.effort is not supported by {runtime}")
    if "stages" in config:
        stages = config["stages"]
        if not isinstance(stages, dict) or set(stages) - set(STAGES):
            raise ValueError(f"{label}.stages accepts initial, followup and escalated only")
        for name, value in stages.items():
            validate_role(runtime, value, f"{label}.stages.{name}", stage=True)


def validate_config(value, *, complete=True):
    workers = validate(value.get("workers", {}))
    if complete:
        for runtime in RUNTIMES:
            roles = workers.get(runtime + "Roles", {})
            if set(roles) != set(ROLES) or any(not {"model", "effort"} <= set(config) for config in roles.values()):
                raise ValueError(f"Global {runtime} model settings are incomplete; run chef doctor")


def initial_config():
    value = json.loads(template_path().read_text(encoding="utf-8"))
    validate_config(value)
    return value


def initialize(current):
    def fill(existing, defaults):
        result = copy.deepcopy(existing)
        for key, value in defaults.items():
            if key not in result:
                result[key] = copy.deepcopy(value)
            elif isinstance(value, dict) and isinstance(result[key], dict):
                result[key] = fill(result[key], value)
        return result

    result = fill(current, initial_config())
    # A legacy base override masked lower-layer stage defaults. Preserve that
    # choice when making those formerly implicit values explicit in one file.
    for runtime in RUNTIMES:
        for role, previous in current.get("workers", {}).get(runtime + "Roles", {}).items():
            selected = result["workers"][runtime + "Roles"][role]
            for stage, config in selected.get("stages", {}).items():
                for key in ("model", "effort"):
                    if key in previous and key in config and key not in previous.get("stages", {}).get(stage, {}):
                        config[key] = previous[key]
    return result


def ensure_global(*, repair=False):
    return user_config.ensure(initialize, validate_config, repair=repair)


def layers(project=None, request=None):
    if request and any(runtime + "Roles" in request for runtime in RUNTIMES):
        raise ValueError(f"Set model and effort only in {user_config.path()}, not worker requests")
    value = ensure_global()["config"]
    return [(str(user_config.path()), value["workers"])]


def resolve(runtime, role, *, project=None, request=None, definition=None, stage="initial", prepared=None):
    if runtime not in RUNTIMES or role not in ROLES or stage not in STAGES:
        raise ValueError("invalid runtime, role or model-selection stage")
    selected = layers(project, request) if prepared is None else prepared
    result = {"sources": {}}
    for source, workers in selected:
        config = workers[runtime + "Roles"][role]
        for values, origin in ((config, source), (config.get("stages", {}).get(stage, {}), source + ":stages." + stage)):
            for key in ("model", "effort"):
                if key in values:
                    result[key] = values[key]
                    result["sources"][key] = origin
    if not {"model", "effort"} <= set(result):
        raise ValueError("Global role settings are incomplete; run chef doctor")
    return result
