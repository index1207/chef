"""Check the selected host and first worker route without starting a model session."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tomllib

from chef.cli import doctor
from chef.guards import mission, subagents
from chef.infrastructure import configuration, native_inventory
from chef.infrastructure.fingerprints import execution_digest
from chef.infrastructure.errors import UsageError
from chef.locations import PLUGIN_ROOT
from chef.slots.configuration import Config as SlotConfig
from chef.workers import backends, codex_hooks, policy, role_settings


def installed(rows, key, value):
    selected = [row for row in rows if row.get(key) == value]
    if len(selected) != 1:
        raise ValueError(f"Expected one installed {value} entry; inspect the host's plugin list")
    return selected[0]


def read_host_json(executable, args, cwd, env):
    result = native_inventory.run([executable, *args], cwd=cwd, env=env)
    if result.returncode:
        raise ValueError(f"{Path(executable).name} {' '.join(args)} failed")
    return json.loads(result.stdout)


def codex_role_available(cwd, directory, role):
    # Codex also discovers project roles. Trust and the live tool schema are
    # checked by the first named dispatch in the host session.
    for folder in (Path(cwd) / ".codex/agents", directory / "agents"):
        matches = []
        for path in folder.glob("*.toml"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if data.get("name") == role:
                matches.append(all(isinstance(data.get(key), str) and data[key].strip()
                                   for key in ("description", "developer_instructions")))
        if matches:
            return len(matches) == 1 and bool(matches[0])
    return False


def host_checks(runtime, cwd, role, native_tool, *, env=None, local=True, overrides=()):
    env = dict(os.environ) if env is None else env
    executable = shutil.which(runtime, path=env.get("PATH"))
    if not executable:
        raise ValueError(f"Install {runtime} and add it to PATH")
    if runtime == "codex":
        inventory = read_host_json(executable, ["plugin", "list", "--marketplace", "chef-codex", "--json"], cwd, env)
    else:
        inventory = native_inventory.native_json(runtime, cwd, env=env)
    if runtime == "grok":
        package = installed(inventory["plugins"], "name", "chef")
        listed = read_host_json(executable, ["plugin", "list", "--json"], cwd, env)
        cached = installed([row for row in listed if row.get("marketplace") == "chef"],
                           "name", "chef")
        if (not package.get("enabled") or not package.get("trusted") or
                Path(package["path"]).resolve() != Path(cached["path"]).resolve()):
            raise ValueError("Compare grok inspect and grok plugin list; follow the Grok marketplace migration in docs/install.md")
        root = Path(package["path"]).resolve()
        if (local and not inventory.get("projectTrusted")) or not any(
                doctor.grok_han_hook(row) and Path(row.get("target", "")).resolve() == root / "hooks/hooks.json"
                for row in inventory["hooks"]):
            raise ValueError("Review folder trust in this project's Grok /hooks before starting a mission")
        if native_tool and not any(row.get("name") == role and
                                   (not role.startswith("chef:") or Path(row["source"].get("path", "")).resolve().is_relative_to(root))
                                   for row in inventory["agents"]):
            raise ValueError(f"Grok has not loaded {role} in this project")
        location = package["path"]
    elif runtime == "claude":
        package = installed(inventory, "id", "chef@chef")
        if not package.get("enabled"):
            raise ValueError("Enable chef@chef in Claude /plugin")
        location = package["installPath"]
        if native_tool:
            details = native_inventory.run([executable, "plugin", "details", "chef@chef"], cwd=cwd, env=env)
            if details.returncode or not any(role.removeprefix("chef:") in line.partition(")")[2].strip().split(", ")
                                             for line in details.stdout.splitlines() if line.strip().startswith("Agents (")):
                raise ValueError(f"Check {role} in Claude /agents and reload the selected plugin")
    else:
        package = installed(inventory["installed"], "pluginId", "chef@chef-codex")
        if not package.get("enabled"):
            raise ValueError("Enable chef@chef-codex and restart Codex")
        directory = Path(env.get("CODEX_HOME") or Path(env.get("HOME") or Path.home()) / ".codex")
        location = directory / "plugins/cache/chef-codex/chef" / package["version"]
        if native_tool and not codex_role_available(cwd, directory, role):
            raise ValueError(f"Register {role} with config register-native --runtime codex, then restart Codex")
        rows = codex_hooks.inventory(executable, cwd, env, overrides, enable_hooks=not local)
        manifest = Path(location) / "codex/hooks.json"
        groups = json.loads(manifest.read_bytes())["hooks"]
        for event, entries in groups.items():
            for entry in entries:
                for hook in entry["hooks"]:
                    command = hook.get("commandWindows", hook["command"]) if os.name == "nt" else hook["command"]
                    commands = {codex_hooks.comparable(value) for value in
                                (command, command.replace("${PLUGIN_ROOT}", str(location)))}
                    if not any(row.get("eventName") == event[:1].lower() + event[1:]
                               and row.get("matcher") == entry.get("matcher")
                               and row.get("pluginId") == "chef@chef-codex" and row.get("source") == "plugin"
                               and Path(row["sourcePath"]).resolve() == manifest.resolve()
                               and codex_hooks.comparable(row.get("command", "")) in commands
                               and row.get("enabled") and row.get("trustStatus") == "trusted" for row in rows):
                        raise ValueError("Review the installed Chef hooks in this project's Codex /hooks and rerun onboarding")
    if local and Path(location).resolve() != PLUGIN_ROOT.resolve():
        raise ValueError(f"Run the selected bundle's chef_cli.py from {location}")
    if not local and execution_digest(Path(location) / "chef") != execution_digest(PLUGIN_ROOT / "chef"):
        raise ValueError(f"Update the {runtime} Chef installation to match the coordinator")
    return str(location)


def check_worker_hooks(candidates, cwd, role, workers):
    for candidate in candidates:
        runtime = candidate["runtime"]
        if not candidate["available"] or runtime not in ("codex", "grok"):
            continue
        settings = dict(workers)
        if candidate.get("binding"):
            settings["activeProfile"] = candidate["binding"]
        try:
            env = backends.environment(runtime, cwd, settings)
            overrides = backends.extra_arguments({"workers": settings}) if runtime == "codex" else []
            host_checks(runtime, cwd, role, False, env=env, local=False, overrides=overrides)
        except (OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            candidate.update(available=False, error=str(error))


def inspect(args):
    cwd = str(Path(args.project or os.getcwd()).resolve(strict=True))
    if not Path(cwd).is_dir():
        raise ValueError("project must be a directory")
    initialized = role_settings.ensure_global()
    report = {"runtime": args.runtime, "bundle": str(PLUGIN_ROOT), "project": cwd, "config": str(initialized["path"]),
              "dispatch": args.dispatch, "executionChecked": False, "checks": [], "roles": {}}
    def check(name, ok, message):
        report["checks"].append({"name": name, "ok": ok, "message": message})

    interpreter = doctor.Report()
    doctor.check_python(interpreter)
    row = interpreter.rows[0]
    check("python", row["level"] == "OK", row["text"])
    adapter = {}
    try:
        located = configuration.locate(cwd, args.runtime)
    except UsageError as error:
        if not isinstance(error.__cause__, mission.AdapterNotFound):
            raise
        check("adapter", not args.project, "Run adapter-init to connect this project. " + str(error))
    else:
        adapter = configuration.read_adapter(located.adapter_path, args.runtime)
        check("adapter", True, str(located.adapter_path))
        if adapter.get("slots", {}).get("enabled"):
            try:
                SlotConfig(located, adapter, args.runtime)
                check("slots", True, "Slot configuration loaded")
            except (UsageError, ValueError) as error:
                check("slots", False, str(error))
    mode = {"mode": args.mode} if args.mode else {}
    if args.profile:
        mode["profile"] = args.profile
    for role in role_settings.ROLES:
        targets = [args.runtime]
        if args.dispatch == "managed":
            route = policy.resolve(mode if role == args.role else {}, adapter.get("workers", {}),
                                   owner_runtime=args.runtime, role=role)
            targets = route["allowedRuntimes"]
        models = {}
        for target in targets:
            settings = role_settings.resolve(target, role)
            models[target] = {field: settings[field] for field in ("model", "effort", "sources")}
        report["roles"][role] = {"agent": backends.project_role(role, {"projectRoles": adapter.get("roles", {})}),
                                 "models": models}
        if args.dispatch == "managed":
            report["roles"][role].update(mode=route["mode"], profiles=route.get("allowedProfiles", []))
    role = report["roles"][args.role]["agent"]
    patterns, problem = subagents.allow_patterns(adapter)
    if problem or (patterns is not None and not subagents.allows(patterns, role)):
        check("role", False, problem or f"{role} is excluded by agents.allow")
    try:
        location = host_checks(args.runtime, cwd, role, args.dispatch == "host")
        check("host", True, location)
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        check("host", False, str(error))
    if args.dispatch == "managed":
        route = policy.resolve(mode, adapter.get("workers", {}), owner_runtime=args.runtime, role=args.role)
        workers = dict(adapter.get("workers", {}))
        if "profiles" in route:
            workers["resolvedProfiles"] = {key: route["profiles"][key] for key in route["allowedProfiles"]}
        candidates = backends.candidates({**adapter, "workers": workers}, cwd, args.role,
                                         allowed_runtimes=route["allowedRuntimes"])
        check_worker_hooks(candidates, cwd, role, workers)
        report["candidates"] = [{key: c[key] for key in ("runtime", "profile", "available", "error") if key in c}
                                for c in candidates]
        check("worker", any(c["available"] for c in candidates), "Selected role, subscription login and required worker hooks")
    report["ok"] = all(row["ok"] for row in report["checks"])
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, choices=role_settings.RUNTIMES)
    parser.add_argument("--dispatch", choices=("host", "managed"), default="host")
    parser.add_argument("--mode", choices=policy.MODES, help="Preview a managed dispatch mode")
    parser.add_argument("--profile", help="Preview a registered account for managed dispatch")
    parser.add_argument("--role", choices=role_settings.ROLES, default="researcher")
    parser.add_argument("--project", help="Require a usable adapter for this project")
    args = parser.parse_args(argv)
    if args.dispatch == "host" and (args.mode or args.profile):
        parser.error("--mode and --profile apply to --dispatch managed")
    try:
        result = inspect(args)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, UsageError, mission.GuardOff, subprocess.SubprocessError) as error:
        result = {"ok": False, "executionChecked": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1
