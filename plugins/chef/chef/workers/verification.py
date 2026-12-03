"""A verifier may execute one owner-bound plan without source edit authority."""

import hashlib
import json
import os
from pathlib import Path

from chef.infrastructure.paths import inside_real_root, same_literal_path, same_path
from chef.locations import PLUGIN_ROOT
from chef.mission.contracts import StateError
from chef.verification.contracts import read_json

LEGACY = PLUGIN_ROOT / "skills/mission/scripts/mission_state.py"
UNIFIED = PLUGIN_ROOT / "chef_cli.py"
CONTEXT_FLAGS = {"--project", "--mission", "--runtime"}


def _read_request(script, arguments):
    if same_literal_path(script, UNIFIED):
        from chef.guards.commands import classify_unified
        from chef.mission.state import readonly_request

        try:
            kind, values = classify_unified(arguments)
        except ValueError:
            return None
        if kind == "state":
            return readonly_request(values, unified=True)
        if kind == "context":
            return _context_request(values)
        return None
    if not same_literal_path(script, LEGACY):
        return None
    from chef.mission.state import readonly_request

    return readonly_request(arguments)


def _context_request(arguments):
    from chef.cli.unified import context_parser

    if any(value in ("-h", "--help") for value in arguments):
        return None
    parser = context_parser()

    def invalid(message):
        raise ValueError(message)

    parser.error = invalid
    try:
        return parser.parse_args(arguments)
    except (ValueError, SystemExit):
        return None


def _reference_reads(data, value, *, base):
    from chef.workers.read_operations import target, text

    path = target(data, value, base=base)
    if not path.is_file():
        raise ValueError("reference queries require one scoped regular file")
    bundle = json.loads(text(path))
    if not isinstance(bundle, dict) or not isinstance(bundle.get("sources"), list):
        raise ValueError("reference query requires a valid source bundle")
    for source in bundle["sources"]:
        if not isinstance(source, dict) or not isinstance(source.get("path"), str):
            raise ValueError("reference query requires exact source paths")
        # check/require_current also hashes live provenance when frozen sources
        # exist, so both effective and provenance paths need read authority.
        target(data, source["path"], base=data["cwd"])
        if "frozen" in source:
            frozen = source["frozen"]
            if not isinstance(frozen, dict) or not isinstance(frozen.get("path"), str):
                raise ValueError("reference query requires an exact frozen path")
            target(data, frozen["path"], base=data["cwd"])


def _owner_scope(data, args, arguments):
    """Bind the execution parser's namespace without any discovery defaults."""
    owner = data["owner"]
    if not hasattr(args, "mission"):
        raise ValueError("worker context queries require mission context with explicit --mission " + owner["mission"]
                         + " --runtime " + owner["runtime"])
    for name in ("mission", "runtime", "project"):
        flag = "--" + name
        count = sum(value == flag or value.startswith(flag + "=") for value in arguments)
        if count != 1 or not getattr(args, name, None):
            expected = data["cwd"] if name == "project" else owner[name]
            raise ValueError("control commands require one explicit " + flag + " " + expected)
    if args.mission != owner["mission"]:
        raise ValueError("control commands require explicit --mission " + owner["mission"])
    if getattr(args, "runtime", None) != owner["runtime"]:
        raise ValueError("control command runtime differs from the parent owner")
    if not Path(args.project).is_absolute():
        raise ValueError("control command project requires the assigned absolute workspace path")
    # Adapter discovery walks lexical ancestors. A filesystem alias can have
    # different ancestors and select a different adapter despite samefile().
    if not same_literal_path(args.project, data["cwd"]):
        raise ValueError("control command project differs from the assigned workspace")


def _read_scope(data, args, arguments, *, cwd):
    from chef.workers.read_operations import target

    _owner_scope(data, args, arguments)
    owner = data["owner"]
    handler = getattr(getattr(args, "handler", None), "__name__", "")
    for key in ("input", "references", "detail", "evidence", "paths"):
        value = getattr(args, key, None)
        if not value:
            continue
        values = value if isinstance(value, list) else [value]
        for name in values:
            if name == "-":
                raise ValueError("control queries require a scoped file instead of unbound stdin")
            base = cwd
            if key in ("references", "detail", "evidence") or handler in ("cmd_reference_show", "cmd_reference_check"):
                base = data["cwd"]
            elif key == "paths":
                base = os.path.join(owner["state"], owner["mission"])
            path = target(data, name, base=base)
            if not path.is_file():
                raise ValueError("control query inputs require scoped regular files")
            if key == "references" or handler in ("cmd_reference_show", "cmd_reference_check"):
                _reference_reads(data, name, base=base)


def control_read_denial(script, arguments, data, *, cwd=None):
    """None for non-query operations; otherwise a scoped query verdict."""
    args = _read_request(script, arguments)
    if args is None:
        values = list(arguments)
        if same_literal_path(script, UNIFIED) and values[:2] == ["config", "show"]:
            return "worker config inspection may initialize global settings; request it from the parent session"
        if same_literal_path(script, LEGACY):
            while len(values) >= 2 and values[0] in CONTEXT_FLAGS:
                values = values[2:]
        if (same_literal_path(script, UNIFIED) or same_literal_path(script, LEGACY)) and values[:1] == ["preflight"]:
            return "worker preflight is not a bounded read; the parent must preflight the registered verifier plan"
        return None
    try:
        _read_scope(data, args, arguments, cwd=cwd or data["cwd"])
        return ""
    except (OSError, ValueError, TypeError, KeyError) as error:
        return "Chef control read scope: " + str(error)


def control_read(script, arguments, data=None, *, cwd=None):
    """Classify a query; supplying worker data also enforces its read scope.

    Worker authorization must supply data. The context-free form is only a
    command catalogue query for guard extensions with their own owner policy.
    """
    if data is None:
        return _read_request(script, arguments) is not None
    return control_read_denial(script, arguments, data, cwd=cwd) == ""


def bind(request, owner):
    value = request.get("verificationPlan")
    if value is None:
        return None
    if request["role"] != "verifier" or not isinstance(value, str) or not value:
        raise ValueError("verificationPlan requires a verifier and a plan path")
    path = (Path(request["project"]) / value).resolve()
    folder = Path(owner["state"]) / owner["mission"]
    if not inside_real_root(folder, path) or not path.is_file():
        raise ValueError("verificationPlan must be a file in the owned mission")
    plan = read_json(path)
    if not isinstance(plan, dict) or not isinstance(plan.get("commands"), list) or not plan["commands"]:
        raise ValueError("verificationPlan needs commands")
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "unit": request["unit"]}


def invocation_denial(script, arguments, data):
    """Explain why an invocation is not this attempt's registered verification."""
    binding = data.get("owner", {}).get("verification")
    if not binding or data.get("role") != "verifier":
        return "role workers cannot change mission or delegation state"
    from chef.workers.read_operations import entrypoint

    try:
        authority = entrypoint(data)
    except (OSError, ValueError, TypeError, KeyError) as error:
        return "verification entry point: " + str(error)
    is_unified = same_literal_path(script, authority["path"])
    if not is_unified and not same_literal_path(script, LEGACY):
        return "verification command must use its registered Chef entry point"
    values = list(arguments)
    options = []
    if is_unified:
        if len(values) < 4 or values[:2] != ["verify", binding["unit"]]:
            return "verification command differs from the assigned unit or operation"
        options = values[2:]
        values = values[:2]
    else:
        while len(values) >= 2 and values[0] in CONTEXT_FLAGS:
            options.extend(values[:2])
            values = values[2:]
        if len(values) != 4 or values[:3] != ["verify", binding["unit"], "--plan"]:
            return "verification command differs from the assigned unit or registered arguments"
        options.extend(values[2:])
    if len(options) % 2:
        return "verification command needs option/value pairs"
    flags = options[::2]
    if set(flags) - (CONTEXT_FLAGS | {"--plan"}) or len(set(flags)) != len(flags):
        return "verification command has unsupported or duplicate options"
    supplied = dict(zip(flags, options[1::2]))
    if "--plan" not in supplied:
        return "verification command requires its plan"
    from chef.mission.state import build_parser

    try:
        args = build_parser(prog="chef" if is_unified else "mission_state.py", unified=is_unified).parse_args(arguments)
        _owner_scope(data, args, arguments)
    except (OSError, ValueError, TypeError, KeyError, StateError, SystemExit) as error:
        return "verification owner scope: " + str(error)
    plan = Path(args.plan)
    if not plan.is_absolute():
        return "verification plan must use its registered absolute path"
    if not same_path(plan, binding["path"]):
        return "verification plan differs from the registered plan"
    if not plan.is_file() or hashlib.sha256(plan.read_bytes()).hexdigest() != binding["sha256"]:
        return "verification plan changed after the worker was assigned"
    return ""


def permitted(script, arguments, data):
    return not invocation_denial(script, arguments, data)


def writable_directories(data, project):
    """The registered verifier's one project-scoped execution lease directory."""
    from contextvars import Context
    from chef.verification import execution

    invocation(data)
    if not same_literal_path(project, data["cwd"]):
        raise ValueError("verification sandbox project differs from the assigned workspace")

    def locate():
        # The child starts with fresh execution context, even if its parent is
        # currently inspecting a different project's execution registry.
        with execution.workspace_scope(project):
            return execution.registry_directory()

    directory = Context().run(locate)
    directory.mkdir(parents=True, exist_ok=True)
    return [str(directory)]


def invocation(data, *, python=None):
    """Build the exact owner-bound argv; callers execute it with stdin=DEVNULL.

    No shell text is needed. This helper grants no general mission mutation
    authority and refuses a plan whose binding has changed.
    """
    binding = data.get("owner", {}).get("verification") or {}
    owner = data.get("owner", {})
    from chef.workers.read_operations import entrypoint

    authority = entrypoint(data)
    if python is not None and not same_literal_path(python, authority["python"]):
        raise ValueError("verification requires its registered Python image")
    arguments = ["verify", binding.get("unit", ""), "--plan", binding.get("path", ""),
                 "--runtime", owner.get("runtime", ""), "--project", data.get("cwd", ""),
                 "--mission", owner.get("mission", "")]
    reason = invocation_denial(authority["path"], arguments, data)
    if reason:
        raise ValueError(reason)
    return [authority["python"], authority["path"], *arguments]
