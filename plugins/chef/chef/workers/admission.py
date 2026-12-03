"""One admission boundary per physical workspace, shared by repair and dispatch."""

import contextlib
import hashlib
import json
import os
import threading
import uuid
from pathlib import Path

from chef.infrastructure import cli_process, user_config
from chef.infrastructure.locking import FileLock
from chef.infrastructure.storage import atomic_write_json

ACTIVITY_BYTES = 1024 * 1024


def workers_directory(root=None):
    return Path(root or os.environ.get("CHEF_WORKERS_HOME") or Path.home() / ".chef/workers").absolute()


def project_path(project, root=None):
    identity = os.stat(project)
    # --home selects a worker store, never a different repair boundary.
    # All runtime installations share the one user configuration namespace.
    encoded = json.dumps([identity.st_dev, identity.st_ino], sort_keys=True,
                         ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return user_config.path().parent / "coordination" / hashlib.sha256(encoded).hexdigest() / "admission.lock"


def _stores_path(project):
    return project_path(project).with_name("worker-stores.json")


def _home(root):
    return os.path.normcase(os.path.realpath(workers_directory(root)))


def _stores(project):
    path = _stores_path(project)
    if path.is_symlink():
        raise ValueError("project worker-store binding cannot be a symbolic link")
    try:
        with path.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
    except FileNotFoundError:
        return {"schema": 1, "stores": {}}
    if len(raw) > 1024 * 1024:
        raise ValueError("project worker-store binding exceeds size limit")
    value = json.loads(raw)
    if not isinstance(value, dict) or value.get("schema") != 1 or not isinstance(value.get("stores"), dict):
        raise ValueError("invalid project worker-store binding")
    for root, row in value["stores"].items():
        if (not isinstance(root, str) or not os.path.isabs(root) or root != _home(root)
                or not isinstance(row, dict) or set(row) != {"indexRequired"}
                or type(row["indexRequired"]) is not bool):
            raise ValueError("invalid project worker-store binding entry")
    return value


def _register(project, root, *, require_index=False):
    """Called only under the physical project's lease, before store mutation."""
    value = _stores(project)
    home = _home(root)
    required = require_index or (Path(home) / "registry.json").exists()
    previous = value["stores"].get(home)
    if previous and previous["indexRequired"] and not (Path(home) / "registry.json").exists():
        raise ValueError("bound worker registry is missing; inspect its interrupted or removed state: " + home)
    row = {"indexRequired": bool(required or (previous or {}).get("indexRequired"))}
    if previous != row:
        value["stores"][home] = row
        atomic_write_json(_stores_path(project), value, create_parents=True, durable=True)


def known_stores(project, root=None):
    """Observe only explicitly bound stores; never scan homes or processes."""
    value = _stores(project)["stores"]
    home = _home(root)
    value.setdefault(home, {"indexRequired": False})
    return {Path(path): row["indexRequired"] for path, row in value.items()}


def _operation_path(project):
    return project_path(project).with_name("provider-operation.json")


def _activities_path(project):
    return project_path(project).with_name("native-activities.json")


def _activities(project):
    path = _activities_path(project)
    if path.is_symlink():
        raise ValueError("project native activities cannot be a symbolic link")
    try:
        with path.open("rb") as stream:
            raw = stream.read(ACTIVITY_BYTES + 1)
    except FileNotFoundError:
        return {"schema": 1, "activities": {}}
    if len(raw) > ACTIVITY_BYTES:
        raise ValueError("project native activities exceed size limit")
    value = json.loads(raw)
    if not isinstance(value, dict) or value.get("schema") != 1 or not isinstance(value.get("activities"), dict):
        raise ValueError("invalid project native activities")
    if len(value["activities"]) > 1024:
        raise ValueError("project native activities exceed record limit")
    for token, row in value["activities"].items():
        if (not isinstance(token, str) or len(token) != 32 or any(char not in "0123456789abcdef" for char in token)
                or not isinstance(row, dict) or set(row) - {"name", "pid", "processStart", "owner", "status", "error"}
                or not isinstance(row.get("name"), str) or not 1 <= len(row["name"]) <= 160
                or type(row.get("pid")) is not int or not 0 < row["pid"] <= 0x7fffffff
                or (row.get("processStart") is not None and not isinstance(row["processStart"], str))
                or row.get("status") not in ("running", "uncertain")
                or not isinstance(row.get("owner"), dict) or set(row["owner"]) != {"runtime", "session", "mission"}
                or any(not isinstance(item, str) or not 1 <= len(item) <= 256 for item in row["owner"].values())
                or ("error" in row and (not isinstance(row["error"], str) or len(row["error"]) > 1600))):
            raise ValueError("invalid project native activity")
    return value


def activity_busy(project):
    """Observe registered native work without treating an exited PID as completion."""
    return bool(_activities(project)["activities"])


def _write_activities(project, value):
    if len(json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")) + 1 > ACTIVITY_BYTES:
        raise ValueError("project native activities exceed size limit")
    atomic_write_json(_activities_path(project), value, create_parents=True, durable=True)


def _activity_change(project, token, expected, replacement):
    """Finish acknowledgements may proceed while an unrelated operation is fenced."""
    from chef.verification.execution import process_start

    if (expected["pid"] != os.getpid()
            or (expected["processStart"] is not None and process_start(os.getpid()) != expected["processStart"])):
        raise ValueError("project native activity process ownership changed")
    with FileLock(project_path(project), "project native activity", timeout=10):
        value = _activities(project)
        if value["activities"].get(token) != expected:
            raise ValueError("project native activity ownership changed")
        if replacement is None:
            del value["activities"][token]
        else:
            value["activities"][token] = replacement
        _write_activities(project, value)


class _ActivityCompletion:
    def __init__(self, row):
        self.row = row
        self.thread = threading.get_ident()
        self.confirmed = False

    def confirm_stopped(self):
        """Called by the trusted native host only after revocation and drain."""
        from chef.verification.execution import process_start

        if (self.row["pid"] != os.getpid() or self.thread != threading.get_ident()
                or (self.row["processStart"] is not None
                    and process_start(os.getpid()) != self.row["processStart"])):
            raise ValueError("native completion belongs to another process or thread")
        self.confirmed = True


@contextlib.contextmanager
def activity(project, name, *, owner):
    """Register a native callback without owning admission for its whole duration.

    The trusted host returns only after its worker has been revoked and drained.
    Exceptions leave a fence; an absent/reused PID is not termination proof for
    host-owned native work and never makes the record disappear automatically.
    """
    if (not isinstance(name, str) or not 1 <= len(name) <= 160 or not isinstance(owner, dict)
            or set(owner) != {"runtime", "session", "mission"}
            or any(not isinstance(item, str) or not 1 <= len(item) <= 256 for item in owner.values())):
        raise ValueError("native activity requires a bounded name and mission owner")
    from chef.verification.execution import process_start

    token = uuid.uuid4().hex
    row = {"name": name, "pid": os.getpid(), "processStart": process_start(os.getpid()),
           "owner": dict(owner), "status": "running"}
    completion = _ActivityCompletion(row)
    with lease(project):
        value = _activities(project)
        if len(value["activities"]) >= 1024:
            raise ValueError("project native activities exceed record limit")
        value["activities"][token] = row
        _write_activities(project, value)
    try:
        yield completion
    except BaseException as error:
        if completion.confirmed:
            _activity_change(project, token, row, None)
        else:
            try:
                _activity_change(project, token, row, {**row, "status": "uncertain", "error": str(error)[:1600]})
            except (OSError, ValueError, RuntimeError):
                pass  # The original durable record still fences maintenance.
        raise
    else:
        _activity_change(project, token, row, None)


def check_uncertain(project, *, recover=False):
    """A healthy inspection is not proof that an old process tree stopped."""
    if recover is not False:
        if not isinstance(recover, Lease):
            raise ValueError("provider operation recovery requires its active project lease")
        recover.validate(project)
    path = _operation_path(project)
    if path.is_symlink():
        raise ValueError("project provider operation cannot be a symbolic link")
    try:
        with path.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
    except FileNotFoundError:
        return
    if len(raw) > 1024 * 1024:
        raise ValueError("project provider operation exceeds size limit")
    value = json.loads(raw)
    if not isinstance(value, dict) or value.get("schema") != 1:
        raise ValueError("invalid project provider operation")
    details = value.get("cleanup")
    if isinstance(details, dict) and cli_process.cleanup_confirmed(details):
        if recover is not False:
            path.unlink()
        return
    raise ValueError("project provider cleanup is unconfirmed; inspect the owned operation: " + str(path))


def _save_uncertain(project, name, error):
    value = {"schema": 1, "operation": name, "phase": "cleanup-unconfirmed", "cleanup": error.details}
    atomic_write_json(_operation_path(project), value, create_parents=True, durable=True)


@contextlib.contextmanager
def operation(project, name, *, supplied):
    """Record before launch; only confirmed cleanup removes the admission fence."""
    supplied.validate(project)
    check_uncertain(project)
    path = _operation_path(project)
    from chef.verification.execution import process_start

    atomic_write_json(path, {"schema": 1, "operation": name, "phase": "prepared", "cleanup": None,
                            "ownerPid": os.getpid(), "ownerStart": process_start(os.getpid())},
                      create_parents=True, durable=True)
    try:
        yield
    except cli_process.CleanupUncertain as error:
        try:
            _save_uncertain(project, name, error)
        except (OSError, TypeError, ValueError):
            pass  # The durable prepared record still fences uncertain cleanup.
        raise
    except Exception:
        # The common process engine confirms cleanup before other failures.
        path.unlink()
        raise
    else:
        path.unlink()


class Lease:
    def __init__(self, project, root):
        self.path = project_path(project, root)
        self.project = os.path.realpath(project)
        self.pid = os.getpid()
        self.thread = threading.get_ident()
        self.active = False

    def validate(self, project, root=None):
        if (not self.active or self.pid != os.getpid() or self.thread != threading.get_ident()
                or self.path != project_path(project, root)):
            raise ValueError("project admission context is not an active matching lease")

    def require_registry(self, root):
        """Fence a missing index as uncertain before the first durable write."""
        self.validate(self.project)
        _register(self.project, root, require_index=True)

    def registry_required(self, root):
        self.validate(self.project)
        return _stores(self.project)["stores"][_home(root)]["indexRequired"]


@contextlib.contextmanager
def lease(project, root=None, supplied=None):
    if supplied is not None:
        if not isinstance(supplied, Lease):
            raise ValueError("project admission context must be a Chef lease")
        supplied.validate(project, root)
        check_uncertain(project, recover=supplied)
        _register(project, root)
        yield supplied
        return
    held = Lease(project, root)
    with FileLock(held.path, "project admission", timeout=10):
        held.active = True
        try:
            check_uncertain(project, recover=held)
            _register(project, root)
            yield held
        finally:
            held.active = False
