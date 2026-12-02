"""Resolve model preferences once, with field provenance and explicit inheritance."""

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


def defaults_path():
    return PLUGIN_ROOT / "config/defaults.json"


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


def layers(project=None, request=None, *, global_workers=None):
    source = defaults_path()
    defaults = json.loads(source.read_text(encoding="utf-8"))
    if set(defaults) != {"workers"}:
        raise ValueError("Chef default configuration requires workers")
    validate(defaults["workers"])
    for runtime in RUNTIMES:
        roles = defaults["workers"].get(runtime + "Roles", {})
        if set(roles) != set(ROLES) or any(not {"model", "effort"} <= set(value) for value in roles.values()):
            raise ValueError("Chef defaults must specify model and effort for every runtime role")
    if global_workers is None:
        global_workers = user_config.read().get("workers", {})
    result = [(str(source), validate(defaults["workers"])),
              (str(user_config.path()), validate(global_workers)),
              ("project", validate({} if project is None else project)),
              ("request", validate({} if request is None else request))]
    return result


def resolve(runtime, role, *, project=None, request=None, definition=None, stage="initial", prepared=None):
    if runtime not in RUNTIMES or role not in ROLES or stage not in STAGES:
        raise ValueError("invalid runtime, role or model-selection stage")
    selected = layers(project, request) if prepared is None else prepared
    result = {"model": "inherit", "effort": "inherit", "sources": {}}

    def apply(config, source):
        for name in ("model", "effort"):
            if name in config:
                result[name] = config[name]
                result["sources"][name] = source

    for index, (source, workers) in enumerate(selected):
        # A project's own role definition remains stronger than personal preferences.
        if index == 2 and definition is not None:
            values = {name: definition[name] or "inherit" for name in ("model", "effort")}
            validate_role(runtime, values, definition["path"])
            apply(values, definition["path"])
        config = workers.get(runtime + "Roles", {}).get(role, {})
        apply(config, source)
        apply(config.get("stages", {}).get(stage, {}), source + ":stages." + stage)
    return result
