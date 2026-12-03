"""Bounded native plugin discovery and semantic installation fingerprints.

Discovery is explicit. Fingerprinting and snapshot checks never invoke a CLI.
Callers mark native metadata paths so ordinary package JSON remains byte-owned.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tomllib

from chef.infrastructure import cli_process

RUNTIMES = ("claude", "codex", "grok")
HOME_VARIABLES = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME", "grok": "GROK_HOME"}
VOLATILE_FIELDS = frozenset({"lastUpdated", "installedAt", "updatedAt", "lastChecked", "lastUsed"})


class InventoryError(ValueError):
    """A discovery failure whose retry policy does not depend on its wording."""

    def __init__(self, message, *, reason, runtime, retryable=False, details=None):
        super().__init__(message)
        self.reason = reason
        self.runtime = runtime
        self.retryable = retryable
        self.details = dict(details or {})


def _canonical(path):
    return os.path.normcase(os.path.realpath(os.fspath(path)))


def _digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def fingerprint(path):
    """Identify a file's complete bytes or a directory's immediate names."""
    path = Path(path)
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        raise ValueError("Native fingerprints cannot follow symbolic links")
    if path.is_dir():
        return {"entries": sorted(item.name for item in path.iterdir())}
    if path.is_file():
        return hashlib.sha256(path.read_bytes()).hexdigest()
    return None


def _plugin_name(value, plugin):
    return isinstance(value, str) and value.split("@", 1)[0].casefold() == plugin.casefold()


def _stable(value):
    if isinstance(value, dict):
        return {key: _stable(item) for key, item in value.items() if key not in VOLATILE_FIELDS}
    if isinstance(value, list):
        return [_stable(item) for item in value]
    return value


def semantic_metadata(value, *, plugin="chef", marketplaces=()):
    """Select one plugin and its explicitly trusted marketplace records.

    Selected records retain nonvolatile fields: trust, enablement, version,
    source and installation location. Unrelated records cannot invalidate them.
    """
    markets = {str(item).casefold() for item in marketplaces}

    def selected_record(item):
        return isinstance(item, dict) and any(
            _plugin_name(item.get(key), plugin) for key in ("name", "id", "plugin", "pluginId"))

    def project(item):
        if selected_record(item):
            return _stable(item)
        if isinstance(item, dict):
            result = {}
            for key, child in item.items():
                if key in VOLATILE_FIELDS:
                    continue
                if _plugin_name(key, plugin) or key.casefold() in markets:
                    result[key] = _stable(child)
                else:
                    nested = project(child)
                    if nested not in (None, {}, []):
                        result[key] = nested
            return result
        if isinstance(item, list):
            return [selected for child in item if (selected := project(child)) not in (None, {}, [])]
        return item if _plugin_name(item, plugin) else None

    return project(value)


def semantic_fingerprint(path, *, plugin="chef", marketplaces=()):
    """Fingerprint explicitly selected native JSON/TOML metadata semantically."""
    path = Path(path)
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        raise ValueError("Native metadata cannot follow symbolic links")
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError("Native metadata must be a regular file")
    raw = path.read_bytes()
    value = (tomllib.loads(raw.decode("utf-8-sig")) if path.suffix.casefold() == ".toml"
             else json.loads(raw.decode("utf-8-sig")))
    return _digest(semantic_metadata(value, plugin=plugin, marketplaces=marketplaces))


def fingerprints(paths, *, metadata_paths=(), plugin="chef", marketplaces=()):
    """Capture a reusable snapshot without native CLI or environment mutation."""
    metadata = {_canonical(path) for path in metadata_paths}
    return {str(Path(path)): (semantic_fingerprint(path, plugin=plugin, marketplaces=marketplaces)
                             if _canonical(path) in metadata else fingerprint(path))
            for path in paths}


def environment_identity(runtimes=RUNTIMES, *, env=None):
    """Observe homes and launch files without requiring every runtime to run."""
    environment = dict(os.environ if env is None else env)
    base = environment.get("USERPROFILE") if os.name == "nt" else environment.get("HOME")
    base = Path(base or Path.home())
    result = {}
    for runtime in runtimes:
        if runtime not in HOME_VARIABLES:
            raise ValueError("Unsupported native plugin runtime: " + str(runtime))
        home = environment.get(HOME_VARIABLES[runtime]) or base / ("." + runtime)
        executable = shutil.which(runtime, path=environment.get("PATH", os.defpath))
        launch = []
        if executable:
            try:
                launch_arguments = cli_process.literal_command([executable])
            except ValueError:
                # Observing an unsupported shim is safe. Selecting it for run()
                # still requires the strict literal-command execution contract.
                launch_arguments = [executable]
            for argument in launch_arguments:
                path = Path(_canonical(argument))
                launch.append({"path": _canonical(path), "sha256": fingerprint(path)})
        result[runtime] = {"home": _canonical(home), "executable": _canonical(executable) if executable else None,
                           "launchIdentity": launch}
    return result


def run(argv, *, cwd, timeout=30, env=None):
    """Run a literal CLI with owned-tree containment and a bounded deadline."""
    return cli_process.run(list(argv), "", cwd=cwd, env=dict(os.environ if env is None else env), timeout=timeout)


def native_json(runtime, cwd, *, timeout=30, env=None):
    """Read inventory once; selection and caching belong to the caller."""
    if runtime not in RUNTIMES:
        raise InventoryError("Unsupported native plugin runtime: " + str(runtime),
                             reason="native-inventory-unsupported-runtime", runtime=runtime)
    environment = dict(os.environ if env is None else env)
    try:
        executable = shutil.which(runtime, path=environment.get("PATH", os.defpath))
    except OSError as error:
        raise InventoryError("Cannot resolve " + runtime + " executable: " + str(error),
                             reason="native-inventory-process-failed", runtime=runtime, retryable=True) from error
    if not executable:
        raise InventoryError("Runtime executable is missing: " + runtime,
                             reason="native-runtime-unavailable", runtime=runtime, retryable=True)
    arguments = ["inspect", "--json"] if runtime == "grok" else ["plugin", "list", "--json"]
    try:
        completed = run([executable, *arguments], cwd=cwd, timeout=timeout, env=environment)
    except cli_process.CleanupUncertain as error:
        raise InventoryError("Cannot confirm " + runtime + " inventory process cleanup",
                             reason="native-inventory-cleanup-unconfirmed", runtime=runtime,
                             details=error.details) from error
    except subprocess.TimeoutExpired as error:
        raise InventoryError("Native " + runtime + " inventory timed out", reason="native-inventory-timeout",
                             runtime=runtime, retryable=True) from error
    except (OSError, RuntimeError) as error:
        raise InventoryError("Cannot inspect " + runtime + " plugins: " + str(error),
                             reason="native-inventory-process-failed", runtime=runtime, retryable=True) from error
    except ValueError as error:
        raise InventoryError(str(error), reason="native-inventory-unsupported-launch", runtime=runtime) from error
    if completed.returncode:
        raise InventoryError("Cannot inspect " + runtime + " plugins: " + completed.stderr.strip(),
                             reason="native-inventory-process-failed", runtime=runtime, retryable=True)
    try:
        value = json.loads(completed.stdout)
    except ValueError as error:
        raise InventoryError("Invalid " + runtime + " plugin inventory", reason="native-inventory-invalid-json",
                             runtime=runtime) from error
    expected = list if runtime == "claude" else dict
    if not isinstance(value, expected):
        raise InventoryError("Invalid " + runtime + " plugin inventory shape",
                             reason="native-inventory-invalid-shape", runtime=runtime)
    return value
