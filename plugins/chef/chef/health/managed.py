"""Recoverable compare-and-swap publication with a durable ownership baseline.

Callers declare exact output files. Journals never grant authority to new paths.
User JSON fields require an explicit editable prefix; unknown edits conflict.
"""

import base64
import hashlib
import json
from pathlib import Path

from chef.infrastructure.locking import FileLock
from chef.infrastructure.storage import atomic_write_json, atomic_write_bytes

SCHEMA = 1
LIMIT = 32 * 1024 * 1024
MISSING = object()


class Conflict(ValueError):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(path):
    path = Path(path)
    if any(part.is_symlink() or getattr(part, "is_junction", lambda: False)() for part in (path, *path.parents)):
        raise Conflict("managed output is a symbolic link: " + str(path))
    if not path.exists():
        return None
    if not path.is_file():
        raise Conflict("managed output is not a file: " + str(path))
    data = path.read_bytes()
    if len(data) > LIMIT:
        raise Conflict("managed output exceeds the size limit: " + str(path))
    return data


def encode(data):
    return None if data is None else base64.b64encode(data).decode("ascii")


def decode(value):
    if value is None:
        return None
    data = base64.b64decode(value, validate=True)
    if len(data) > LIMIT:
        raise Conflict("managed snapshot exceeds the size limit")
    return data


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def replace(path, data, expected):
    if snapshot(path) != expected:
        raise Conflict("concurrent edit preserved: " + str(path))
    if data is None:
        if expected is not None:
            Path(path).unlink()
    else:
        atomic_write_bytes(Path(path), data, create_parents=True, durable=True)


def merge_json(previous, desired, current, *, editable=(), managed=()):
    """Three-way merge preserving only explicitly editable user changes."""
    editable = [tuple(value.split(".")) for value in editable]
    managed = [tuple(value.split(".")) for value in managed]
    overrides = {}

    def under(path, prefixes):
        return any(path[:len(prefix)] == prefix for prefix in prefixes)

    def merge(old, new, actual, path=()):
        if actual == old or actual == new:
            return new
        if under(path, managed):
            return new
        objects = all(value is MISSING or isinstance(value, dict) for value in (old, new, actual))
        if under(path, editable) and not objects:
            if new != old:
                raise Conflict("source and user override conflict: " + ".".join(path))
            overrides[".".join(path)] = actual
            return actual
        if objects:
            old, new, actual = [value if isinstance(value, dict) else {} for value in (old, new, actual)]
            result = {}
            for key in old.keys() | new.keys() | actual.keys():
                value = merge(old.get(key, MISSING), new.get(key, MISSING), actual.get(key, MISSING), (*path, key))
                if value is not MISSING:
                    result[key] = value
            return result
        raise Conflict("unrecognized generated-file edit: " + (".".join(path) or "<root>"))

    result = merge(previous, desired, current)
    return result, {key: value for key, value in overrides.items() if value is not MISSING}


def read_manifest(directory, owner):
    path = Path(directory) / "manifest.json"
    data = snapshot(path)
    if data is None:
        return {"schema": SCHEMA, "owner": owner, "files": {}}
    value = json.loads(data)
    if value.get("schema") != SCHEMA or value.get("owner") != owner or not isinstance(value.get("files"), dict):
        raise Conflict("managed state belongs to a different owner or unsupported schema")
    for path, entry in value["files"].items():
        if (not Path(path).is_absolute() or not isinstance(entry, dict)
                or set(entry) != {"desired", "applied", "sha256"}):
            raise Conflict("invalid managed ownership baseline")
        try:
            desired, applied = decode(entry["desired"]), decode(entry["applied"])
        except (ValueError, TypeError) as error:
            raise Conflict("invalid managed ownership contents") from error
        if entry["sha256"] != (digest(applied) if applied is not None else None):
            raise Conflict("managed ownership checksum differs")
    return value


def recover(directory, allowed, owner=None):
    """Caller holds the same bundle lock as publish()."""
    journal = Path(directory) / "transaction.json"
    if not journal.exists():
        return False
    payload = json.loads(snapshot(journal))
    if (payload.get("schema") != SCHEMA or not isinstance(payload.get("entries"), list)
            or payload.get("phase") not in ("prepared", "committed")
            or owner is not None and payload.get("owner") != owner):
        raise Conflict("invalid managed transaction")
    entries = payload["entries"]
    seen = set()
    for entry in entries:
        path = Path(entry["path"])
        if str(path) not in allowed or str(path) in seen:
            raise Conflict("transaction contains an undeclared output")
        seen.add(str(path))
        before, after = decode(entry["before"]), decode(entry["after"])
        if snapshot(path) not in (before, after):
            raise Conflict("concurrent edit preserved during recovery: " + str(path))
    if payload.get("phase") != "committed":
        for entry in reversed(entries):
            path = Path(entry["path"])
            before, after = decode(entry["before"]), decode(entry["after"])
            if snapshot(path) == after:
                replace(path, before, after)
    journal.unlink()
    return True


def reconcile(directory, owner, outputs, *, repair=False, legacy=None, editable=None,
              managed=None, regenerate=(), validate=None, expected=None):
    """Plan and publish one generation; inspect never repairs or creates files."""
    directory = Path(directory).absolute()
    outputs = {Path(path).absolute(): value for path, value in outputs.items()}
    legacy, editable, managed = legacy or {}, editable or {}, managed or {}
    manifest_path = directory / "manifest.json"
    reserved = {directory / name for name in ("manifest.json", "transaction.json", "bundle.lock", "bundle.lock.gate")}
    if reserved.intersection(outputs):
        raise ValueError("managed outputs cannot replace ownership or transaction metadata")
    allowed = {str(path) for path in (*outputs, manifest_path)}
    if any(value is not None and not isinstance(value, bytes) for value in outputs.values()):
        raise ValueError("managed outputs must be bytes or an explicit removal")
    if not repair:
        return _plan(directory, owner, outputs, legacy, editable, managed, regenerate, validate, expected)
    directory.mkdir(parents=True, exist_ok=True)
    with FileLock(str(directory / "bundle.lock"), "health generation", timeout=5):
        recover(directory, allowed, owner)
        result = _plan(directory, owner, outputs, legacy, editable, managed, regenerate, validate, expected)
        if result["conflicts"]:
            return result
        before = result.pop("_before")
        entries = [{"path": str(path), "before": encode(before[path]), "after": encode(data)}
                   for path, data in result.pop("_outputs").items() if before[path] != data]
        if not entries:
            result["status"] = "healthy"
            return result
        journal = directory / "transaction.json"
        payload = {"schema": SCHEMA, "phase": "prepared", "owner": owner, "entries": entries}
        atomic_write_json(journal, payload, create_parents=True, durable=True)
        try:
            for entry in entries:
                replace(Path(entry["path"]), decode(entry["after"]), decode(entry["before"]))
            if validate is not None:
                validate({Path(entry["path"]): decode(entry["after"]) for entry in entries
                          if Path(entry["path"]) != manifest_path})
            if expected is not None:
                for path, old in expected.items():
                    if path not in outputs and snapshot(path) != old:
                        raise Conflict("source changed before generation activation: " + str(path))
        except BaseException:
            recover(directory, allowed, owner)
            raise
        atomic_write_json(journal, {**payload, "phase": "committed"}, durable=True)
        journal.unlink()
        result["status"] = "repaired"
        return result


def _plan(directory, owner, outputs, legacy, editable, managed, regenerate, validate, expected):
    if (directory / "transaction.json").exists():
        return {"status": "recovery-required", "conflicts": [], "changed": [], "overrides": {}}
    manifest_path = directory / "manifest.json"
    before = {manifest_path: snapshot(manifest_path)}
    previous = read_manifest(directory, owner)
    if snapshot(manifest_path) != before[manifest_path]:
        raise Conflict("ownership baseline changed during inspection")
    files, planned, conflicts, overrides = {}, {}, [], {}
    regenerated = {str(Path(path).absolute()) for path in regenerate}
    for path, desired in outputs.items():
        key = str(path)
        actual = snapshot(path)
        before[path] = actual
        if expected is not None and path in expected and actual != expected[path]:
            conflicts.append(key + ": input changed")
            continue
        old = previous["files"].get(key)
        applied = desired
        if desired is None:
            owned = old is not None and actual == decode(old["applied"])
            if actual is not None and not owned and digest(actual) != legacy.get(key):
                conflicts.append(key + ": cannot remove unowned contents")
                continue
            files[key] = {"desired": None, "applied": None, "sha256": None}
            planned[path] = None
            continue
        if actual not in (None, desired) and key not in regenerated:
            if old is None:
                if digest(actual) != legacy.get(key):
                    conflicts.append(key + ": no owned baseline for existing contents")
                    continue
            else:
                try:
                    old_json, new_json, actual_json = json.loads(decode(old["desired"])), json.loads(desired), json.loads(actual)
                except (ValueError, TypeError):
                    if actual != decode(old["applied"]):
                        conflicts.append(key + ": unrecognized generated-file edit")
                        continue
                else:
                    try:
                        merged, changes = merge_json(old_json, new_json, actual_json,
                                                     editable=editable.get(key, ()), managed=managed.get(key, ()))
                    except Conflict as error:
                        conflicts.append(key + ": " + str(error))
                        continue
                    applied = json_bytes(merged) if changes or merged != json.loads(desired) else desired
                    if changes:
                        overrides[key] = changes
        files[key] = {"desired": encode(desired), "applied": encode(applied), "sha256": digest(applied)}
        planned[path] = applied
    if validate is not None and not conflicts:
        validate(planned)
    manifest = {"schema": SCHEMA, "owner": owner, "files": files,
                "generation": digest(json_bytes(files))}
    planned[manifest_path] = json_bytes(manifest)
    for path, data in (expected or {}).items():
        if snapshot(path) != data:
            conflicts.append(str(path) + ": input changed")
    for path, data in before.items():
        if snapshot(path) != data:
            conflicts.append(str(path) + ": concurrent edit")
    changed = [str(path) for path, value in planned.items() if before[path] != value]
    return {"status": "conflict" if conflicts else "stale" if changed else "healthy",
            "changed": changed, "conflicts": conflicts, "overrides": overrides, "_outputs": planned, "_before": before}
