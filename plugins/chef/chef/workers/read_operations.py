"""Bounded UTF-8 queries for guarded role workers.

Project query providers are trusted adapter extensions, not shell commands chosen
by a worker. Their implementation remains responsible for validating its domain
specific read operation. This module fixes the executable, authority and scope.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from chef.infrastructure.paths import inside_real_root, same_path, same_literal_path
from chef.infrastructure.python import running_executable
from chef.locations import PLUGIN_ROOT

SCRIPT = PLUGIN_ROOT / "chef_cli.py"
MAX_BYTES = 1024 * 1024
MAX_LINES = 1000
IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}\Z")


def fingerprint(path):
    path = Path(path)
    if not path.is_absolute() or not path.is_file() or path.is_symlink():
        raise ValueError("query authority must be an absolute regular file")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sources(value):
    if not isinstance(value, dict):
        raise ValueError("workers.readOnlySources must map exact files to SHA-256 hashes")
    result = {}
    for name, expected in value.items():
        if (not isinstance(name, str) or not isinstance(expected, str)
                or not re.fullmatch(r"[0-9a-f]{64}", expected)):
            raise ValueError("read-only source requires an absolute file and SHA-256 hash")
        path = Path(name)
        if fingerprint(path) != expected:
            raise ValueError("read-only source changed: " + name)
        result[str(path.resolve())] = expected
    return result


def executable_path(value):
    """Resolve an executable, including this process's Windows app alias."""
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("query provider executable must be an absolute path")
    try:
        path = path.resolve(strict=True)
        fingerprint(path)
        return path
    except OSError:
        # AppExecutionAlias files cannot be read as PE images. Only the alias
        # of this already-running Python can be resolved without launching it.
        if os.name != "nt" or not same_literal_path(value, sys.executable):
            raise
        actual = running_executable()
        fingerprint(actual)
        return actual


def python_script_index(command, *, flags=("-I", "-B")):
    """Locate an exact script after the explicitly supported literal flags."""
    index, seen = 1, set()
    while index < len(command) and command[index].startswith("-"):
        value = command[index]
        if value not in flags or value in seen:
            raise ValueError("unsupported or duplicate Python query option")
        seen.add(value)
        index += 1
    if index >= len(command):
        raise ValueError("Python query providers require an exact implementation file")
    return index


def alias_identity(path):
    metadata = Path(path).lstat()
    return {"device": metadata.st_dev, "inode": metadata.st_ino, "mtimeNs": metadata.st_mtime_ns,
            "size": metadata.st_size, "tag": getattr(metadata, "st_reparse_tag", 0)}


def current_app_alias(image):
    """Bind only the current Windows app alias, never a discovered file alias."""
    if os.name != "nt" or same_literal_path(sys.executable, image):
        return None
    try:
        fingerprint(sys.executable)
        return None
    except (OSError, ValueError):
        identity = alias_identity(sys.executable)
        if identity["tag"] != 0x8000001B:  # IO_REPARSE_TAG_APPEXECLINK
            return None
        return {"path": str(Path(sys.executable).absolute()), "identity": identity}


def bind(settings, cwd):
    """Freeze trusted adapter declarations before a worker starts."""
    from chef.infrastructure import extension_host

    python = executable_path(sys.executable)
    script = SCRIPT.resolve(strict=True)
    result = {"schema": 1, "sources": sources(settings.get("readOnlySources", {})), "queries": {},
              "entrypoint": {"path": str(script), "sha256": fingerprint(script),
                             "python": str(python), "pythonSha256": fingerprint(python)}}
    alias = current_app_alias(python)
    if alias is not None:
        result["entrypoint"]["pythonAlias"] = alias
    queries = settings.get("readOnlyQueries", {})
    if not isinstance(queries, dict):
        raise ValueError("workers.readOnlyQueries must be an object")
    for name, value in queries.items():
        if not isinstance(name, str) or not IDENTIFIER.fullmatch(name) or not isinstance(value, dict):
            raise ValueError("read-only query provider requires an identifier and object")
        if set(value) - {"command", "extension", "authorityFiles", "timeoutSeconds"}:
            raise ValueError("unknown read-only query provider option")
        command = extension_host.resolve(value, legacy_key="command", python=str(python))
        if (not isinstance(command, list) or not command
                or any(not isinstance(part, str) or "\x00" in part or (not part and "extension" not in value)
                       for part in command)):
            raise ValueError("read-only query provider command must be a fixed argv")
        executable = executable_path(command[0])
        executable_hash = fingerprint(executable)
        # Shell interpreters and Python code/module switches would escape the
        # fixed implementation-file authority below.
        name_part = executable.name.casefold().removesuffix(".exe")
        if name_part in ("sh", "bash", "zsh", "cmd", "powershell", "pwsh"):
            raise ValueError("read-only query providers cannot use a shell interpreter")
        authorities = sources(value.get("authorityFiles", {}))
        if "extension" in value:
            script_index = python_script_index(command)
            if (len(command) <= script_index + 2 or command[script_index + 1] != "--entrypoint"
                    or not same_literal_path(command[script_index], extension_host.PLUGIN_ROOT / "extension_host.py")):
                raise ValueError("read-only query extension needs the current Chef host command")
            # The descriptor is resolved by Chef, so its official host and
            # exact extension entry point are runtime authorities. They do not
            # need versioned Chef paths in the adapter's stored declaration.
            for authority in (Path(command[script_index]), Path(command[script_index + 2]),
                              Path(extension_host.__file__).resolve()):
                authority_name = str(authority.resolve(strict=True))
                observed = fingerprint(authority)
                if authority_name in authorities and authorities[authority_name] != observed:
                    raise ValueError("read-only query extension authority changed")
                authorities[authority_name] = observed
        if re.fullmatch(r"python(?:\d+(?:\.\d+)*)?|py", name_part):
            script = Path(command[python_script_index(command)])
            if not script.is_absolute() or str(script.resolve()) not in authorities:
                raise ValueError("query provider script must be bound in authorityFiles")
        timeout = value.get("timeoutSeconds", 10)
        if type(timeout) is not int or not 1 <= timeout <= 30:
            raise ValueError("query provider timeoutSeconds must be between 1 and 30")
        result["queries"][name] = {"command": [str(executable), *command[1:]], "authorityFiles": authorities,
                                    "executableSha256": executable_hash, "timeoutSeconds": timeout}
    return result


def parser():
    result = argparse.ArgumentParser(prog="chef query", allow_abbrev=False)
    sub = result.add_subparsers(dest="operation", required=True)
    for operation in ("read", "exists", "search"):
        item = sub.add_parser(operation, allow_abbrev=False)
        item.add_argument("--path", required=True)
        if operation == "read":
            item.add_argument("--start", type=int, default=1)
            item.add_argument("--limit", type=int, default=200)
        elif operation == "search":
            item.add_argument("--text", required=True, help="literal text, not a regular expression")
            item.add_argument("--limit", type=int, default=100)
    extension = sub.add_parser("extension", allow_abbrev=False)
    extension.add_argument("--provider", required=True)
    extension.add_argument("--request", required=True, help="one JSON request object")
    return result


def parse(arguments):
    # argparse normally accepts duplicate scalar options; a guarded invocation
    # must have one unambiguous value for every option.
    options = [part.split("=", 1)[0] for part in arguments if part.startswith("--")]
    if len(options) != len(set(options)):
        raise ValueError("query options cannot be repeated")
    try:
        value = parser().parse_args(arguments)
    except SystemExit as error:
        raise ValueError("unsupported query arguments") from error
    if hasattr(value, "limit") and not 1 <= value.limit <= MAX_LINES:
        raise ValueError("query limit must be between 1 and 1000")
    if hasattr(value, "start") and not 1 <= value.start <= 1000000:
        raise ValueError("query start must be between 1 and 1000000")
    if value.operation == "extension":
        if len(value.request.encode("utf-8")) > 16384:
            raise ValueError("query extension request is too large")
        value.request = json.loads(value.request)
        if not isinstance(value.request, dict):
            raise ValueError("query extension request must be an object")
    elif value.operation == "search" and (not value.text or len(value.text) > 4096):
        raise ValueError("query search text must contain 1 to 4096 characters")
    return value


def target(data, name, *, base=None):
    if not isinstance(name, str) or not name or "\x00" in name:
        raise ValueError("query path must be nonempty text")
    path = Path(os.path.realpath(os.path.join(base or data["cwd"], name)))
    source_map = data.get("readOperations", {}).get("sources", {})
    if inside_real_root(data["cwd"], path) or same_path(data["cwd"], path):
        return path
    expected = source_map.get(str(path))
    if expected is None:
        raise ValueError("query path is outside the workspace and registered exact references")
    if fingerprint(path) != expected:
        raise ValueError("registered read-only reference changed")
    return path


def provider(data, name):
    value = data.get("readOperations", {}).get("queries", {}).get(name)
    if value is None:
        raise ValueError("query provider is not registered for this worker")
    if fingerprint(value["command"][0]) != value["executableSha256"]:
        raise ValueError("query provider executable changed")
    sources(value["authorityFiles"])
    return value


def validate(data, value):
    if data.get("phase") != "work":
        raise ValueError("queries require an active worker execution phase")
    entrypoint(data)
    if value.operation == "extension":
        provider(data, value.provider)
    else:
        target(data, value.path)


def entrypoint(data):
    """Read only the entry point frozen by the dispatcher's trusted bind call."""
    contract = data.get("readOperations") or {}
    value = contract.get("entrypoint")
    if contract.get("schema") != 1 or not isinstance(value, dict):
        raise ValueError("query entry point binding is missing; start a new worker")
    for path_key, hash_key in (("path", "sha256"), ("python", "pythonSha256")):
        if (not isinstance(value.get(path_key), str) or not Path(value[path_key]).is_absolute()
                or not isinstance(value.get(hash_key), str)
                or not re.fullmatch(r"[0-9a-f]{64}", value[hash_key])
                or fingerprint(value[path_key]) != value[hash_key]):
            raise ValueError("registered query " + path_key + " identity changed")
    alias = value.get("pythonAlias")
    if alias is not None and (not isinstance(alias, dict) or not isinstance(alias.get("path"), str)
                              or not Path(alias["path"]).is_absolute()
                              or alias_identity(alias["path"]) != alias.get("identity")):
        raise ValueError("registered query Python app alias identity changed")
    return value


def permitted(script, arguments, data):
    try:
        if not same_literal_path(script, entrypoint(data)["path"]) or arguments[:1] != ["query"]:
            return False
        validate(data, parse(arguments[1:]))
        return True
    except (OSError, ValueError, TypeError, KeyError):
        return False


def invocation_denial(payload):
    """None for another command; empty string for an authorized query."""
    from chef.guards.commands import control_invocation, single_command_tokens

    inputs = payload.get("tool_input") or {}
    command = str(inputs.get("command") or "")
    tool = str(payload.get("tool_name") or "")
    calls = [(script, args) for script, args in control_invocation(command, tool)
             if re.split(r"[\\/]", script)[-1].casefold() == "chef_cli.py" and args[:1] == ["query"]]
    if not calls:
        return None
    try:
        argv = single_command_tokens(command, tool)
        binding = entrypoint(payload["han_worker"])
        index = python_script_index(argv, flags=("-B",))
        alias = binding.get("pythonAlias") or {}
        executable_matches = same_literal_path(argv[0], binding["python"]) or bool(
            alias.get("path") and same_literal_path(argv[0], alias["path"]))
        if (len(argv) <= index + 1 or not Path(argv[0]).is_absolute()
                or not executable_matches
                or not same_literal_path(argv[index], binding["path"]) or argv[index + 1] != "query"):
            raise ValueError("queries require the exact Chef interpreter and entry point")
        if len(calls) != 1:
            raise ValueError("queries require one exact invocation")
        validate(payload["han_worker"], parse(calls[0][1][1:]))
        return ""
    except (OSError, ValueError, TypeError, KeyError) as error:
        return "Chef read query: " + str(error)


def native_read_denial(payload):
    """Apply the same reference scope to native file/search tools."""
    tool = payload.get("tool_name")
    if tool not in ("Read", "Grep", "Glob"):
        return None
    try:
        data, inputs = payload["han_worker"], payload.get("tool_input") or {}
        names = [inputs[key] for key in ("path", "file_path", "filePath") if key in inputs]
        if tool == "Read" and not names:
            raise ValueError("native file reads require an exact path")
        for name in names or [data["cwd"]]:
            target(data, name, base=read_base(payload, data))
        if tool == "Glob":
            pattern = inputs.get("pattern", "")
            if (not isinstance(pattern, str) or os.path.isabs(pattern)
                    or ".." in re.split(r"[\\/]", pattern) or re.match(r"^[A-Za-z]:", pattern)):
                raise ValueError("native glob patterns must remain inside their query root")
        return ""
    except (OSError, ValueError, TypeError, KeyError) as error:
        return "Chef read scope: " + str(error)


def read_base(payload, data):
    inputs = payload.get("tool_input") or {}
    base = payload.get("cwd") or data["cwd"]
    supplied = inputs.get("cwd") or inputs.get("workdir")
    if supplied:
        base = os.path.realpath(os.path.join(base, supplied))
    target(data, base)
    return base


def _literal_paths(arguments, *, valued=(), switches=(), case_sensitive=False):
    paths = []
    index = 0
    while index < len(arguments):
        value = arguments[index]
        option = value if case_sensitive else value.casefold()
        if value == "--":
            paths.extend(arguments[index + 1:])
            break
        if option in valued:
            index += 1
            if index >= len(arguments):
                raise ValueError("missing read option value")
            if option in ("-path", "-literalpath"):
                paths.append(arguments[index])
        elif option not in switches:
            if value.startswith("-"):
                raise ValueError("unsupported read option; use a bounded Chef query")
            paths.append(value)
        index += 1
    return paths


def readonly_shell_denial(payload):
    """Bound literal legacy reads; never infer paths from arbitrary shell code."""
    from chef.guards.commands import readonly, single_command_tokens

    data = payload.get("han_worker")
    inputs = payload.get("tool_input") or {}
    tool = payload.get("tool_name", "")
    command = str(inputs.get("command") or "")
    if (not data or data.get("role") not in ("researcher", "code-reviewer", "reviewer-small")
            or tool not in ("Bash", "PowerShell") or not readonly(command, tool)):
        return None
    try:
        values = single_command_tokens(command, tool)
        name = re.split(r"[\\/]", values[0])[-1].casefold().removesuffix(".exe")
        args = values[1:]
        if name in ("echo", "write-output") or name == "pwd" and not args:
            return ""
        if name == "cat":
            paths = _literal_paths(args, switches=("-n", "--number", "-b", "--number-nonblank", "-s", "--squeeze-blank"))
        elif name in ("head", "tail"):
            paths = _literal_paths(args, valued=("-n", "-c", "--lines", "--bytes"))
        elif name in ("get-content", "get-item", "get-childitem", "test-path", "ls", "get-filehash"):
            paths = _literal_paths(args,
                valued=("-path", "-literalpath", "-encoding", "-totalcount", "-tail", "-n", "-algorithm"),
                switches=("-raw", "-force", "-file", "-directory", "-name", "-hidden", "-recurse",
                          "-l", "-a", "-la", "-al", "-r", "--all", "--long"))
        elif name == "certutil" and len(args) in (2, 3) and args[0].casefold() == "-hashfile":
            paths = [args[1]]
        elif name == "sed" and len(args) >= 3 and args[0] == "-n":
            paths = args[2:]
        elif name in ("rg", "grep"):
            positionals = _literal_paths(args,
                valued=("-e", "--regexp", "-g", "--glob", "-t", "--type", "-m", "--max-count", "-A", "-B", "-C"),
                switches=("-n", "--line-number", "-i", "--ignore-case", "-F", "--fixed-strings", "-l",
                          "--files-with-matches", "--no-heading", "--files", "--hidden", "--no-ignore",
                          "-s", "--smart-case", "--case-sensitive", "-v", "--invert-match", "-w",
                          "--word-regexp", "--column", "-o", "--only-matching", "--count", "--json",
                          "--stats", "--no-follow"), case_sensitive=True)
            has_pattern = any(value.split("=", 1)[0] in ("-e", "--regexp") for value in args)
            paths = positionals if "--files" in args or has_pattern else positionals[1:]
        elif name == "git":
            # Status is inherently a workspace query. Diff must explicitly
            # disable executable external/text conversion drivers.
            if args[:1] == ["status"] and all(value in ("--short", "-s", "--porcelain", "--branch", "-b") for value in args[1:]):
                paths = []
            elif (args[:1] == ["diff"] and "--no-ext-diff" in args and "--no-textconv" in args
                    and "--" in args):
                split = args.index("--")
                if any(value not in ("--no-ext-diff", "--no-textconv", "--cached", "--staged", "--name-only",
                                     "--stat", "--numstat", "--check", "--no-color") for value in args[1:split]):
                    raise ValueError("unsupported git read options; use a registered query provider")
                paths = args[split + 1:]
            else:
                raise ValueError("use bounded git status/diff or a registered read query provider")
        else:
            raise ValueError("use a bounded Chef read/search/exists query for this read operation")
        for path in paths or [data["cwd"]]:
            if any(char in path for char in "*?[]{},") or path.startswith(("~", "@")) or "::" in path:
                raise ValueError("legacy reads require literal paths; use native Glob or a bounded query")
            target(data, path, base=read_base(payload, data))
        return ""
    except (OSError, ValueError, TypeError, KeyError, IndexError) as error:
        return "Chef read scope: " + str(error)


def text(path):
    with path.open("rb") as handle:
        value = handle.read(MAX_BYTES + 1)
    if len(value) > MAX_BYTES:
        raise ValueError("query file exceeds the 1 MiB read limit")
    return value.decode("utf-8-sig")


def execute(data, value):
    validate(data, value)
    if value.operation == "extension":
        from chef.workers import process

        selected = provider(data, value.provider)
        request = {"schema": 1, "project": data["cwd"], "role": data["role"],
                   "request": value.request, "readOnlySources": data.get("readOperations", {}).get("sources", {})}
        active_path = Path(data["owner"]["state"]) / "ACTIVE" if data.get("owner", {}).get("state") else None
        active_before = active_path.read_bytes() if active_path else None
        cancel_path = Path(data["cancelPath"]) if data.get("cancelPath") else None

        def cancelled():
            return bool(cancel_path and cancel_path.exists()) or bool(
                active_path and (not active_path.exists() or active_path.read_bytes() != active_before))

        result = process.run(selected["command"], json.dumps(request, ensure_ascii=True), cwd=data["cwd"],
                             env=os.environ.copy(), timeout=selected["timeoutSeconds"], cancelled=cancelled)
        if result.returncode:
            raise ValueError("query provider failed: " + result.stderr[-2000:])
        if len(result.stdout.encode("utf-8")) > MAX_BYTES:
            raise ValueError("query provider output exceeds 1 MiB")
        if cancelled():
            raise ValueError("query worker ownership changed during provider execution")
        provider(data, value.provider)
        return {"provider": value.provider, "result": json.loads(result.stdout)}
    path = target(data, value.path)
    if value.operation == "exists":
        return {"path": str(path), "exists": path.exists(),
                "kind": "file" if path.is_file() else "directory" if path.is_dir() else "missing"}
    if not path.is_file():
        raise ValueError("read/search query requires one regular file")
    content = text(path)
    target(data, value.path)  # Detect a changed external reference after reading.
    lines = content.splitlines()
    if value.operation == "read":
        selected = lines[value.start - 1:value.start - 1 + value.limit]
        return {"path": str(path), "start": value.start, "lines": selected,
                "truncated": value.start - 1 + len(selected) < len(lines)}
    matches = [{"line": index, "text": line} for index, line in enumerate(lines, 1) if value.text in line]
    return {"path": str(path), "matches": matches[:value.limit], "truncated": len(matches) > value.limit}


def capabilities(tools, query_names=(), *, structured=True):
    tools = set(tools)
    result = []
    if structured and tools.intersection(("Bash", "PowerShell")):
        result.extend(("read.file", "read.exists", "read.search"))
        result.extend("query:" + name for name in sorted(query_names))
    else:
        if "Read" in tools:
            result.append("read.file")
        if "Glob" in tools:
            result.append("read.exists")
        if "Grep" in tools:
            result.append("read.search")
    return result


def instructions(query_names=()):
    if any(not isinstance(name, str) or not IDENTIFIER.fullmatch(name) for name in query_names):
        raise ValueError("invalid read-only query provider identifier")
    executable = '"' + str(executable_path(sys.executable)) + '"'
    script = '"' + str(SCRIPT) + '"'
    return ("\nBounded UTF-8 queries are available through one literal shell invocation: "
            + executable + " " + script + " query read --path <file> [--start 1 --limit 200]. "
            "Use query exists --path <file> for optional files and query search --path <file> --text <literal> "
            "for search. Each query reads only this workspace or an exact registered reference. "
            "Do not add shell conditions, substitutions, pipes, redirects or Python -c wrappers. "
            "A configured project provider is invoked with query extension --provider <id> --request <JSON-object>. "
            "Query output is JSON with escaped Unicode so shell code pages cannot corrupt its text. "
            "If no shell tool is provided, use the supplied Read/Grep/Glob tools; project query providers require a shell capability. "
            "Registered project query provider IDs: " + (", ".join(sorted(query_names)) or "none") + ".")


def main(argv=None):
    from chef.workers import context

    arguments = list(sys.argv[1:] if argv is None else argv)
    if any(value in ("--help", "-h") for value in arguments):
        parser().parse_args(arguments)
        return 0
    try:
        data = context.read()
        if data is None:
            raise ValueError("queries require a live Chef worker context")
        result = execute(data, parse(arguments))
        if context.read() != data:
            raise ValueError("query worker context changed during execution")
        print(json.dumps({"schema": 1, "ok": True, **result}, ensure_ascii=True))
        return 0
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        print(json.dumps({"schema": 1, "ok": False, "error": str(error)}, ensure_ascii=True))
        return 1
