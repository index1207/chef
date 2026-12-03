"""Execute a registered Python extension after loading this Chef installation.

The caller owns extension registration and authorization. This host does not
grant permissions or select another installation from extension configuration.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import importlib.abc
import importlib.machinery
from pathlib import Path
import runpy

import chef

PLUGIN_ROOT = Path(__file__).resolve().parents[2]


def _text(value, label, *, empty=False):
    if not isinstance(value, str) or "\0" in value or (not empty and not value):
        raise ValueError(f"{label} must be a literal string without NUL")
    return value


def validate_declaration(value):
    """Validate extension data without storing a particular Chef host path.

    Registration and entry-point authority remain the caller's responsibility.
    Arguments are argv data, including any shell characters; this contract has
    no environment expansion or shell execution fields.
    """
    if not isinstance(value, dict) or set(value) - {"entrypoint", "arguments", "python"}:
        raise ValueError("Extension declaration supports only entrypoint, arguments and python")
    script = Path(_text(value.get("entrypoint"), "Extension entry point"))
    if not script.is_absolute() or not script.is_file():
        raise ValueError("Extension entry point must be an absolute existing file")
    arguments = value.get("arguments", [])
    if not isinstance(arguments, list):
        raise ValueError("Extension arguments must be an array of literal strings")
    result = {"entrypoint": str(script.resolve(strict=True)),
              "arguments": [_text(item, "Extension argument", empty=True) for item in arguments]}
    if "python" in value:
        executable = Path(_text(value["python"], "Extension Python"))
        if not executable.is_absolute() or not executable.is_file():
            raise ValueError("Extension Python must be an absolute existing executable")
        result["python"] = str(executable)
    return result


def declaration(entrypoint, args=(), *, python=None):
    """Build JSON registration data whose host is selected at execution time."""
    if not isinstance(args, (list, tuple)):
        raise ValueError("Extension arguments must be an array of literal strings")
    value = {"entrypoint": str(entrypoint), "arguments": list(args)}
    if python is not None:
        value["python"] = str(python)
    return validate_declaration(value)


def resolve(spec, *, legacy_key="command", python=None):
    """Resolve a registered extension through this executing Chef installation.

    Existing command/run values pass through unchanged for their existing
    consumers to validate and execute. A declaration cannot be combined with
    either legacy field. The optional Python argument is only a default when
    registration does not select an interpreter.
    """
    if not isinstance(spec, dict) or legacy_key not in ("command", "run"):
        raise ValueError("Extension execution requires a command or run specification")
    if "extension" not in spec:
        return spec.get(legacy_key)
    if any(key in spec for key in ("command", "run", "env", "environment", "shell")):
        raise ValueError("Extension declaration cannot be combined with command, run, environment or shell")
    value = validate_declaration(spec["extension"])
    return command(value["entrypoint"], value["arguments"], python=value.get("python", python))


def command(entrypoint, args=(), *, python=None):
    """Build the isolated official entry point argv; never use PYTHONPATH."""
    script = Path(entrypoint)
    executable = Path(python or sys.executable)
    if not script.is_absolute() or not script.is_file():
        raise ValueError("Extension entry point must be an absolute existing file")
    if not executable.is_absolute() or not executable.is_file():
        raise ValueError("Extension Python must be an absolute existing executable")
    return [str(executable), "-I", "-B", str(PLUGIN_ROOT / "extension_host.py"),
            "--entrypoint", str(script.resolve(strict=True)), "--", *map(str, args)]


class _ExtensionFinder(importlib.abc.MetaPathFinder):
    """Resolve extension-local siblings after the standard and Chef paths."""

    def __init__(self, directory):
        self.finder = importlib.machinery.FileFinder(str(directory),
            (importlib.machinery.SourceFileLoader, importlib.machinery.SOURCE_SUFFIXES))

    def find_spec(self, fullname, path=None, target=None):
        if path is not None or fullname == "chef" or fullname.startswith("chef."):
            return None
        return self.finder.find_spec(fullname, target)


def execute(entrypoint, arguments=()):
    """Preserve cwd and stdio while exposing the selected extension's siblings."""
    expected = PLUGIN_ROOT / "chef/__init__.py"
    if not expected.samefile(chef.__file__):
        raise ValueError("Extension host loaded Chef from another installation")
    script = Path(entrypoint)
    if not script.is_absolute() or not script.is_file():
        raise ValueError("Extension entry point must be an absolute existing file")
    script = script.resolve(strict=True)
    finder = _ExtensionFinder(script.parent)
    previous = sys.argv
    try:
        # The official package is already loaded and its path remains first.
        # A fallback finder supports normal extension sibling imports without
        # adding arbitrary PYTHONPATH or cwd entries to Chef's import path.
        sys.meta_path.append(finder)
        sys.argv = [str(script), *map(str, arguments)]
        runpy.run_path(str(script), run_name="__main__")
    finally:
        sys.argv = previous
        sys.meta_path.remove(finder)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entrypoint", required=True)
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not sys.flags.isolated:
        parser.error("Use the official extension host command with Python -I")
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    arguments = args.arguments[1:] if args.arguments[:1] == ["--"] else args.arguments
    execute(args.entrypoint, arguments)
    return 0
