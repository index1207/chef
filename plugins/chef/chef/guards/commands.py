"""Recognize bounded read operations without mistaking argument data for code."""

import os
import re
import shlex
import shutil
import stat
import sys
from pathlib import Path

from chef.guards.shell import command_fragments, unquote
from chef.infrastructure.paths import same_literal_path
from chef.infrastructure.python import launcher_directory, running_executable


def tokens(command):
    values = shlex.split(command, posix=False)
    if values and values[0] == "&":
        values.pop(0)
    return [unquote(value) for value in values]


def single_command_tokens(command, tool="Bash", *, allow_stdin_null=False):
    """Parse one literal invocation, never discard executable shell syntax.

    This is deliberately smaller than a shell grammar. A POSIX null stdin may
    be accepted by a caller which explicitly owns that invocation; file input,
    output redirects, expansion, grouping and command chains are not accepted.
    """
    if not isinstance(command, str) or not command.strip():
        raise ValueError("unsupported shell syntax: expected one literal command")
    source = command.strip()
    if tool == "PowerShell" and source.startswith("&"):
        if len(source) < 2 or not source[1].isspace():
            raise ValueError("unsupported shell syntax: invalid invocation operator")
        source = source[1:].lstrip()
    quote = ""
    index = 0
    while index < len(source):
        char = source[index]
        if char in "\r\n\x00" or char == "`" or source.startswith("$(", index):
            raise ValueError("unsupported shell syntax: expansion or control character")
        if quote:
            if char == quote:
                quote = ""
                if index + 1 < len(source) and not source[index + 1].isspace():
                    raise ValueError("unsupported shell syntax: combined quoted argument")
            elif char == "$" and quote == '"':
                raise ValueError("unsupported shell syntax: variable expansion")
            elif char == "\\" and tool != "PowerShell" and quote == '"' and index + 1 < len(source) and source[index + 1] in '\\"$`':
                raise ValueError("unsupported shell syntax: escaped quoted argument")
        elif char in "\"'":
            if index and not source[index - 1].isspace():
                raise ValueError("unsupported shell syntax: combined quoted argument")
            quote = char
        elif char == "<":
            if (allow_stdin_null and tool == "Bash" and (not index or source[index - 1].isspace())
                    and re.fullmatch(r"<\s*/dev/null\s*", source[index:])):
                source = source[:index].rstrip()
                break
            raise ValueError("unsupported shell syntax: input redirection")
        elif char in ";|&{}()>$%#" or (char == "\\" and tool != "PowerShell"):
            raise ValueError("unsupported shell syntax: chaining, expansion or redirection")
        index += 1
    if quote:
        raise ValueError("unsupported shell syntax: unterminated quote")
    try:
        result = tokens(source)
    except ValueError as error:
        raise ValueError("unsupported shell syntax: malformed arguments") from error
    if not result:
        raise ValueError("unsupported shell syntax: expected one literal command")
    return result


def classify_unified(arguments):
    """Classify a unified CLI invocation using the CLI's command catalogue.

    This is routing, not authorization. Consumers must still apply the target
    command's argument parser and their owner/project policy.
    """
    from chef.cli import unified

    values = list(arguments)
    if not values:
        raise ValueError("Chef command is required")
    group, rest = values[0], values[1:]
    if group == "mission":
        if rest[:1] and rest[0] in unified.TRANSITIONS:
            return "lifecycle", rest
        if rest[:1] == ["enter"]:
            return "entry", rest[1:]
        if rest[:1] == ["set"]:
            return "state", values
        if rest[:1] and rest[0] in unified.MISSION_STATE:
            return "state", rest
        raise ValueError("Unsupported Chef mission operation")
    if group in unified.STATE_GROUPS:
        return "state", values
    if group == "health":
        return "health", values
    if group in ("context", "query") or group in unified.GROUPS:
        return group, rest
    raise ValueError("Unsupported Chef command")


def readonly(command, tool="Bash"):
    try:
        masked = re.sub(r'''"[^"\r\n]*"|'[^'\r\n]*' ''', "", command, flags=re.VERBOSE)
        if any(char in masked for char in (">", "<", "&", "%", "(", ")")):
            return False
        fragments = command_fragments(command, tool)
        return bool(fragments) and all(read_fragment(fragment) for fragment in fragments)
    except (ValueError, TypeError):
        return False


def read_fragment(fragment):
    values = tokens(fragment)
    if not values or any(value in (">", ">>", "2>", "2>>", "*>", "*>>") for value in values):
        return False
    # Shell substitution is executable even when it is inside a quoted argument.
    if "$(" in fragment or "`" in fragment:
        return False
    name = re.split(r"[\\/]", values[0])[-1].casefold().removesuffix(".exe")
    args = values[1:]
    if name in ("rg", "grep"):
        return not any(value.split("=", 1)[0] in ("--pre", "--hostname-bin")
                       or (value.startswith(("\\", "-")) and "\\" in value) for value in args)
    if name in ("cat", "head", "tail", "pwd", "ls", "get-content", "get-item", "get-childitem", "test-path",
                "select-string", "select-object", "get-filehash", "write-output", "echo"):
        return not any(char in fragment for char in (";", "&", ">", "<", "{" , "}"))
    if name == "sed":
        return len(args) >= 2 and args[0] == "-n" and bool(re.fullmatch(r"\d+(?:,\d+|,\$)?p", args[1]))
    if name == "certutil":
        return len(args) in (2, 3) and args[0].casefold() == "-hashfile"
    if name == "git":
        return (bool(args) and args[0] in ("status", "diff", "show", "log", "rev-parse", "ls-files", "ls-tree")
                and not any(value.split("=", 1)[0] in ("--output", "--ext-diff", "--exec", "--config-env") for value in args))
    if name == "p4":
        return p4_readonly(args)
    return False


def p4_readonly(args):
    """Bounded VCS queries, excluding output files and connection-side logging."""
    args = list(args)
    while args and args[0].startswith("-"):
        option = args.pop(0)
        if option in ("-ztag", "-s", "-I"):
            continue
        if option in ("-c", "-d", "-p", "-u", "-C", "-H", "-F") and args:
            args.pop(0)
            continue
        return False
    if not args:
        return False
    return classify_p4(args[0], args[1:]) == "read"


def classify_p4(command, args):
    """Classify an already parsed Perforce operation, independent of authority."""
    command, args = command.casefold(), list(args)
    if command == "resolve":
        from chef.guards.p4 import parse_resolve

        parsed = parse_resolve(args)
        return "preview" if parsed and parsed[0] in ("-n", "-N") else "write"
    if command in ("change", "changelist", "client"):
        spec = len(args) == 2 and (not args[1].startswith("-") if command == "client"
                                    else bool(re.fullmatch(r"[1-9][0-9]*", args[1])))
        return "read" if args[:1] == ["-o"] and (len(args) == 1 or spec) else "write"
    if command in ("set", "login"):
        return "read" if args == ([] if command == "set" else ["-s"]) else "write"
    if command == "print":
        return "write" if any(value.startswith("-o") for value in args) else "read"
    if command in ("info", "where", "fstat", "opened", "diff", "diff2", "describe", "grep",
                   "changes", "files", "have", "ignores", "filelog", "annotate", "dirs"):
        return "read"
    from chef.guards.contracts import P4_WRITE_COMMANDS

    return "write" if command in P4_WRITE_COMMANDS else "unknown"


def control_invocation(command, tool="Bash"):
    """Return actual control script invocations, never filenames inside search data."""
    result = []
    for fragment in command_fragments(command, tool):
        try:
            values = tokens(fragment)
        except ValueError:
            continue
        invocation = _control_tokens(values)
        if invocation is not None:
            result.append(invocation)
    return result


def single_control_invocation(command, tool="Bash", *, allow_stdin_null=False):
    """Return one bounded control invocation or reject unsupported shell forms."""
    values = single_command_tokens(command, tool, allow_stdin_null=allow_stdin_null)
    return _control_tokens(values, strict=True)


def trusted_python(executable):
    """Recognize this interpreter or the exact owned launcher Chef creates."""
    selected = executable if os.path.isabs(executable) else shutil.which(executable)
    if not selected:
        return False
    if same_literal_path(selected, sys.executable):
        return True
    try:
        if same_literal_path(selected, running_executable()):
            return True
    except (OSError, ValueError):
        return False
    if os.name == "nt":
        return False
    try:
        path = Path(selected)
        directories = [launcher_directory()]
        context_path = os.environ.get("CHEF_WORKER_CONTEXT")
        if context_path and os.path.isabs(context_path):
            directories.append(launcher_directory(cache_root=Path(context_path).parent / "interpreters"))
        if not any(same_literal_path(path, directory / name) for directory in directories for name in ("python", "python3")):
            return False
        metadata = path.lstat()
        expected = ("#!/bin/sh\nexec " + shlex.quote(str(Path(sys.executable).absolute())) + ' "$@"\n').encode("utf-8")
        return (stat.S_ISREG(metadata.st_mode) and metadata.st_uid == os.getuid()
                and metadata.st_size == len(expected)
                and not metadata.st_mode & 0o022 and os.access(path, os.X_OK)
                and path.read_bytes() == expected)
    except (OSError, ValueError):
        return False


def _python_script_arguments(values):
    values = list(values)
    while values and values[0].startswith("-"):
        option = values.pop(0)
        if option == "--":
            break
        if option in ("-B", "-u", "-E", "-I", "-s", "-S", "-P", "-q"):
            continue
        if option == "-X" and values and values[0] in ("utf8", "utf8=0", "utf8=1", "warn_default_encoding"):
            values.pop(0)
            continue
        if option in ("-Xutf8", "-Xutf8=0", "-Xutf8=1", "-Xwarn_default_encoding"):
            continue
        # -cCODE/-mMODULE are executable modes too, not just their spaced forms.
        raise ValueError("worker control launcher has unsupported Python options")
    return values


def _control_tokens(values, *, strict=False):
    values = list(values)
    if not values:
        return None
    executable = re.split(r"[\\/]", values[0])[-1].casefold()
    if re.fullmatch(r"(?:python(?:\d+(?:\.\d+)*)?|py)(?:\.exe)?", executable):
        try:
            if strict and not trusted_python(values[0]):
                raise ValueError("worker control launcher is not the current Chef interpreter")
            values = _python_script_arguments(values[1:])
        except ValueError:
            if strict:
                raise
            return None
    if not values:
        return None
    name = re.split(r"[\\/]", values[0])[-1].casefold()
    if name in ("mission_state.py", "mission_entry.py", "mission_control.py",
                "worker.py", "chef_cli.py", "han-mission", "chef-mission"):
        return values[0], values[1:]
    if name in ("echo", "write-output") and len(values) > 1 and values[1] in ("han-mission", "chef-mission"):
        return values[1], values[2:]
    return None


def owned_worker_command_denial(payload, command, tool):
    """Match compact worker/review options to the session reported by the host."""
    if "--session" not in command and "--job" not in command:
        return ""
    for script, argv in control_invocation(command, tool):
        options = argv[:argv.index("--")] if "--" in argv else argv
        flags = {value.split("=", 1)[0] for value in options if value.startswith("--")}
        name = re.split(r"[\\/]", script)[-1].casefold()
        worker = options if name == "worker.py" else []
        if name == "chef_cli.py" and options[:1] == ["worker"]:
            worker = options[1:]
        if worker[:1] == ["--home"]:
            worker = worker[2:]
        elif worker and worker[0].startswith("--home="):
            worker = worker[1:]
        if not ((worker[:1] in (["dispatch"], ["run"]) and "--session" in flags)
                or (name == "chef_cli.py" and options[:1] == ["review"] and "--job" in flags)):
            continue
        for flag, expected in (("--session", payload.get("session_id")),
                               ("--runtime", payload.get("han_runtime", "claude"))):
            supplied = []
            for index, value in enumerate(options):
                if value == flag:
                    supplied.append(options[index + 1] if index + 1 < len(options) else "")
                elif value.startswith(flag + "="):
                    supplied.append(value.split("=", 1)[1])
            if not expected or supplied != [expected]:
                return f"Chef worker/review command requires {flag} of this host session"
    return ""
