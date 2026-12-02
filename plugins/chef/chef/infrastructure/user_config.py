"""One user-wide Chef configuration, shared by all runtime installations."""

import json
from pathlib import Path

from chef.infrastructure.locking import FileLock
from chef.infrastructure.storage import atomic_write_json, make_private_directory

MAX_BYTES = 1024 * 1024
CONFIG_VERSION = 1


def path():
    return Path.home() / ".chef" / "config.json"


def snapshot(source):
    try:
        with source.open("rb") as stream:
            payload = stream.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return {}, None
    if len(payload) > MAX_BYTES:
        raise ValueError(f"Chef global configuration exceeds 1 MiB: {source}")
    try:
        value = json.loads(payload)
    except ValueError as error:
        raise ValueError(f"Invalid Chef global configuration: {source}") from error
    if not isinstance(value, dict):
        raise ValueError(f"Chef global configuration must be an object: {source}")
    return value, payload


def read():
    return snapshot(path())[0]


def ensure(initialize, validate, *, repair=False):
    """Publish initialization once; never replace existing choices or invalid data."""
    source = path()

    def ready(value):
        version = value.get("configVersion")
        if version is not None and (type(version) is not int or version != CONFIG_VERSION):
            raise ValueError(f"Unsupported Chef configVersion: {version!r}; update Chef before reading {source}")
        validate(value, complete=False)
        if version == CONFIG_VERSION:
            try:
                validate(value, complete=True)
                return True
            except ValueError:
                if not repair:
                    raise
        return False

    value, _ = snapshot(source)
    if ready(value):
        return {"status": "ready", "path": str(source), "config": value}
    make_private_directory(source.parent)
    with FileLock(source.with_suffix(".lock"), "Chef global config", timeout=10):
        value, before = snapshot(source)
        if ready(value):
            return {"status": "ready", "path": str(source), "config": value}
        if source.is_symlink():
            raise ValueError(f"Inspect the linked global configuration before initializing it: {source}")
        initialized = initialize(value)
        initialized["configVersion"] = CONFIG_VERSION
        validate(initialized, complete=True)
        if len(json.dumps(initialized, ensure_ascii=False, indent=2).encode("utf-8")) + 1 > MAX_BYTES:
            raise ValueError("Initialized Chef global configuration exceeds 1 MiB")
        if snapshot(source)[1] != before:
            raise ValueError("Chef global configuration changed during initialization; retry")
        atomic_write_json(source, initialized, durable=True)
        return {"status": "created" if before is None else "completed", "path": str(source), "config": initialized}
