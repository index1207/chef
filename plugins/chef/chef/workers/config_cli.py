"""Inspect effective model settings and register and synchronize Codex role preferences."""

import argparse
import json
import os
import re
import tomllib
from pathlib import Path

from chef.guards.adapters import GuardOff
from chef.infrastructure import configuration, user_config
from chef.infrastructure.errors import UsageError
from chef.infrastructure.storage import atomic_write_text
from chef.locations import PLUGIN_ROOT
from chef.workers import backends, codex_registration, role_settings


def render(runtime, source, config):
    """Keep role instructions intact; native headers are generated from model settings."""
    if runtime == "codex":
        parsed = tomllib.loads(source)
        if all((parsed.get(field) or "inherit") == config[key]
               for field, key in (("model", "model"), ("model_reasoning_effort", "effort"))):
            return source
        header, separator, body = source.partition("developer_instructions")
        if not separator:
            raise ValueError("Codex role has no developer_instructions")
        for field, key in (("model", "model"), ("model_reasoning_effort", "effort")):
            header = re.sub(r"(?m)^" + field + r"[ \t]*=.*\n?", "", header)
            if config[key] != "inherit":
                header = header.rstrip() + "\n" + field + " = " + json.dumps(config[key]) + "\n"
        return header.rstrip() + "\n\n" + separator + body
    opening, header, body = source.split("---", 2)
    if opening.strip():
        raise ValueError("role has invalid frontmatter")
    for key in ("model", "effort"):
        header, count = re.subn(r"(?m)^" + key + r":[^\n]*", lambda _: key + ": " + config[key], header)
        if not count:
            header = header.rstrip() + "\n" + key + ": " + config[key] + "\n"
    return "---" + header + "---" + body


def inspect(runtime=None, role=None, *, project=None, stage="initial"):
    initialized = role_settings.ensure_global()
    result = {"global": str(user_config.path()), "initialization": initialized["status"],
              "globalExists": user_config.path().is_file(), "stage": stage, "adapters": {}, "roles": {}}
    for target in ((runtime,) if runtime else role_settings.RUNTIMES):
        adapter = {}
        if project is not None:
            located = configuration.locate(project, target)
            adapter = configuration.read_adapter(located.adapter_path, target)
            result["adapters"][target] = str(located.adapter_path)
        result["roles"][target] = {}
        for selected in ((backends.role_name(role),) if role else role_settings.ROLES):
            settings = {**backends.bindings.settings(adapter, located.project if project is not None else None,
                                                    runtimes=(target,)), "stage": stage}
            config = role_settings.resolve(target, selected, stage=stage)
            result["roles"][target][selected] = {
                **{key: config[key] for key in ("model", "effort", "sources")},
            }
            row = result["roles"][target][selected]
            try:
                if target == "codex":
                    bare = {key: value for key, value in settings.items() if key != "resolvedRoleDefinitions"}
                    path, custom = backends.definition_path(target, selected, bare)
                    if not custom:
                        found = codex_registration.state(codex_registration.agents_directory() / path.name)
                        row.update(nativeRegistration=found.removeprefix("conflict: "),
                                   nativeRegistrationRequired=found != "registered")
                        if found != "registered":
                            row.update(nativeSettings=None, nativeObservationRequired=True, nativeSyncRequired=False)
                            continue
                registered = backends.native_settings(target, selected, settings)
                bundled = backends.native_settings(target, selected, settings, registered=False)
                row.update(nativeSettings=registered,
                    nativeSyncRequired=any(config[key] != registered[key] for key in ("model", "effort")),
                    nativeObservationRequired=any(config[key] != bundled[key] or registered[key] != bundled[key]
                                                  for key in ("model", "effort")))
            except (OSError, ValueError, KeyError) as error:
                row.update(nativeSyncRequired=True, nativeError=str(error))
    return result


def sync_codex():
    """Only change model fields in existing, uncustomized Chef registrations."""
    directory = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "agents"
    role_settings.ensure_global()
    preferences = user_config.path().read_bytes() if user_config.path().exists() else None
    prepared = role_settings.layers()
    planned = []
    missing = []
    unchanged = []
    for role in role_settings.ROLES:
        name = "chef-" + role + ".toml"
        target = directory / name
        if not target.is_symlink() and not target.exists():
            missing.append(str(target))
            continue
        if target.is_symlink() or not target.is_file():
            raise ValueError("registered Chef role must be a regular file: " + str(target))
        current = target.read_text(encoding="utf-8")
        expected = backends.read_definition("codex", PLUGIN_ROOT / "codex/agents" / name)
        actual = backends.read_definition("codex", target)
        if actual["instructions"] != expected["instructions"]:
            raise ValueError("registered Chef instructions differ; inspect before syncing: " + str(target))
        config = role_settings.resolve("codex", role, prepared=prepared)
        rendered = render("codex", current, config)
        if rendered != current:
            planned.append((target, current, rendered))
        else:
            unchanged.append(str(target))
    if (user_config.path().read_bytes() if user_config.path().exists() else None) != preferences:
        raise ValueError("global preferences changed during native role sync; retry")
    for target, before, rendered in planned:
        if target.read_text(encoding="utf-8") != before:
            raise ValueError("registered Chef role changed during sync: " + str(target))
        atomic_write_text(target, rendered)
    return {"updated": [str(target) for target, _, _ in planned],
            "unchanged": unchanged, "missing": missing, "reloadRequired": bool(planned),
            "instruction": ("Restart the Codex session after changing registered roles." if planned else
                            "No registered role changed; sync-native never registers missing roles."
                            + (" Run register-native --runtime codex to add them." if missing else ""))}


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    sub = result.add_subparsers(dest="command", required=True)
    show = sub.add_parser("show")
    show.add_argument("--runtime", choices=role_settings.RUNTIMES)
    show.add_argument("--role", choices=role_settings.ROLES)
    show.add_argument("--project", help="include the selected project's role definitions and overrides")
    show.add_argument("--stage", choices=role_settings.STAGES, default="initial")
    sync = sub.add_parser("sync-native")
    sync.add_argument("--runtime", choices=("codex",), required=True)
    register = sub.add_parser("register-native")
    register.add_argument("--runtime", choices=("codex",), required=True)
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "register-native":
            value = codex_registration.register(render)
        elif args.command == "sync-native":
            value = sync_codex()
        else:
            value = inspect(args.runtime, args.role, project=args.project, stage=args.stage)
        print(json.dumps(value, ensure_ascii=False))
        return 1 if value.get("conflicts") else 0
    except (OSError, ValueError, KeyError, RuntimeError, UsageError, GuardOff) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return 1
