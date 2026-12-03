"""Invocation-local POSIX spawn records shared by nested bounded CLI calls.

The short gate covers durable intent, spawn and group registration. Closing a
subtree prevents further nested spawns before its registered groups are killed.
An interrupted intent is evidence of uncertainty, never evidence of cleanup.
"""

from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import signal
import stat
import sys
import tempfile
import time
import uuid

CONTEXT_ENV = "CHEF_CLI_CONTAINMENT"


class ContainmentError(RuntimeError):
    pass


class _DarwinBSDInfo(ctypes.Structure):
    # ABI: apple-oss-distributions/xnu, bsd/sys/proc_info.h (proc_bsdinfo).
    _fields_ = [("prefix", ctypes.c_uint32 * 12), ("command", ctypes.c_char * 16),
                ("name", ctypes.c_char * 32), ("files", ctypes.c_uint32),
                ("group", ctypes.c_uint32), ("job_count", ctypes.c_uint32),
                ("terminal", ctypes.c_uint32), ("terminal_group", ctypes.c_uint32),
                ("nice", ctypes.c_int32), ("start_seconds", ctypes.c_uint64),
                ("start_microseconds", ctypes.c_uint64)]


def _darwin_library():
    library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    library.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    library.proc_pidinfo.restype = ctypes.c_int
    library.proc_listpgrppids.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
    library.proc_listpgrppids.restype = ctypes.c_int
    return library


def _darwin_process_info(pid):
    try:
        value = _DarwinBSDInfo()
        library = _darwin_library()
        count = library.proc_pidinfo(pid, 3, 0, ctypes.byref(value), ctypes.sizeof(value))
        if count != ctypes.sizeof(value) or value.prefix[3] != pid or not value.start_seconds:
            return None
        return {"start": f"darwin:{value.start_seconds}:{value.start_microseconds}",
                "status": value.prefix[1], "group": value.group}
    except (OSError, AttributeError):
        return None


def darwin_group_terminated(group):
    """Query only this process group; unknown native results remain unconfirmed."""
    try:
        library = _darwin_library()
        ctypes.set_errno(0)
        count = library.proc_listpgrppids(group, None, 0)
        if count <= 0 or count > 65536 or ctypes.get_errno():
            return False
        capacity = count + 16
        for _ in range(3):
            values = (ctypes.c_int * capacity)()
            ctypes.set_errno(0)
            count = library.proc_listpgrppids(group, values, ctypes.sizeof(values))
            if count < 0 or ctypes.get_errno():
                return False
            if count < capacity:
                break
            capacity *= 2
        else:
            return False
        if count == 0:
            try:
                os.killpg(group, 0)
            except ProcessLookupError:
                return True
            return False
        for pid in values[:count]:
            if pid <= 0:
                return False
            info = _darwin_process_info(pid)
            if info is None:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    continue
                return False
            if info["group"] != group or info["status"] != 5:  # Darwin SZOMB
                return False
        return True
    except (OSError, AttributeError, ValueError):
        return False


def process_start(pid):
    if sys.platform == "darwin":
        info = _darwin_process_info(pid)
        return info["start"] if info is not None else None
    try:
        return (Path("/proc") / str(pid) / "stat").read_text().rpartition(")")[2].split()[19]
    except (OSError, ValueError, IndexError):
        return None


def _write(directory, payload):
    temporary = directory / (".record-" + uuid.uuid4().hex)
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, directory / "records.json")
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _locked(directory, timeout=5):
    import fcntl

    descriptor = os.open(directory / "gate", os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ContainmentError("owned invocation spawn gate is busy")
                time.sleep(0.01)
        yield
    finally:
        os.close(descriptor)


def _read(directory, token):
    info = directory.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or (directory / "records.json").is_symlink() or (directory / "gate").is_symlink()):
        raise ContainmentError("owned invocation directory identity changed")
    value = json.loads((directory / "records.json").read_text(encoding="utf-8"))
    if value.get("schema") != 1 or value.get("token") != token or not isinstance(value.get("runs"), dict):
        raise ContainmentError("owned invocation records changed")
    return value


def _subtree(runs, root):
    selected = {root}
    while True:
        added = {key for key, record in runs.items() if record.get("parent") in selected}
        if added <= selected:
            return selected
        selected.update(added)


def _check_open(runs, parent):
    while parent is not None:
        record = runs[parent]
        if record.get("state") != "running":
            raise ContainmentError("owned invocation subtree is closing")
        parent = record.get("parent")


class Invocation:
    def __init__(self, directory, token, run_id, root):
        self.directory = directory
        self.token = token
        self.run_id = run_id
        self.root = root

    def reference(self):
        return {"directory": str(self.directory), "token": self.token, "run": self.run_id}

    def records(self):
        with _locked(self.directory):
            value = _read(self.directory, self.token)
            ids = _subtree(value["runs"], self.run_id)
            return [dict(value["runs"][key]) for key in ids]

    def begin_close(self):
        with _locked(self.directory):
            value = _read(self.directory, self.token)
            ids = _subtree(value["runs"], self.run_id)
            for key in ids:
                if value["runs"][key]["state"] not in ("complete", "aborted"):
                    value["runs"][key]["closing"] = True
            # Ancestor checks use both state and closing, including pending runs.
            value["runs"][self.run_id]["state"] = "closing"
            _write(self.directory, value)
            return [dict(value["runs"][key]) for key in ids]

    def complete(self):
        with _locked(self.directory):
            value = _read(self.directory, self.token)
            for key in _subtree(value["runs"], self.run_id):
                value["runs"][key]["state"] = "complete"
            _write(self.directory, value)

    def discard(self):
        if self.root:
            for name in ("records.json", "gate"):
                (self.directory / name).unlink(missing_ok=True)
            try:
                self.directory.rmdir()
            except OSError:
                pass


@contextmanager
def spawning(environment):
    """Register a subprocess group before allowing an outer close to proceed."""
    if sys.platform == "darwin" and process_start(os.getpid()) is None:
        raise ContainmentError("native process identity is unavailable before spawn")
    inherited = os.environ.get(CONTEXT_ENV)
    root = inherited is None
    if root:
        directory = Path(tempfile.mkdtemp(prefix="chef-cli-owned-", dir=environment.get("TMPDIR") or None))
        directory.chmod(0o700)
        token, parent = uuid.uuid4().hex, None
        _write(directory, {"schema": 1, "token": token, "runs": {}})
    else:
        reference = json.loads(inherited)
        directory, token, parent = Path(reference["directory"]), reference["token"], reference["run"]
        if not directory.is_absolute():
            raise ContainmentError("owned invocation path is not absolute")
    run_id = uuid.uuid4().hex
    invocation = Invocation(directory, token, run_id, root)
    with _locked(directory):
        value = _read(directory, token)
        if parent is not None:
            _check_open(value["runs"], parent)
            owner = value["runs"][parent]
            if owner.get("closing") or owner.get("pgid") != os.getpgrp():
                raise ContainmentError("owned invocation creator group changed")
        value["runs"][run_id] = {"id": run_id, "parent": parent, "state": "pending",
                                  "creator": os.getpid(), "creatorStart": process_start(os.getpid())}
        _write(directory, value)
        child_environment = {**environment, CONTEXT_ENV: json.dumps(invocation.reference(), separators=(",", ":"))}
        def commit(pid):
            value["runs"][run_id].update(state="running", pid=pid, pgid=pid, rootStart=process_start(pid))
            _write(directory, value)

        def abort():
            value["runs"][run_id]["state"] = "aborted"
            _write(directory, value)

        yield invocation, child_environment, commit, abort


def signal_groups(records, group_confirmed=None):
    """Signal registered groups only; never signal a reused leader incarnation."""
    by_id = {record.get("id"): record for record in records}

    def depth(record):
        count, parent = 0, record.get("parent")
        while parent is not None and parent in by_id:
            count += 1
            parent = by_id[parent].get("parent")
        return count

    for record in sorted(records, key=depth, reverse=True):
        if record["state"] in ("complete", "aborted"):
            continue
        pid = record.get("pid")
        if not isinstance(pid, int) or record.get("pgid") != pid:
            raise ContainmentError("owned invocation contains an uncommitted spawn")
        current = process_start(pid)
        if current is None:
            if group_confirmed is not None and group_confirmed({"platform": "posix", "pgid": pid}):
                continue
            try:
                os.killpg(pid, 0)
            except ProcessLookupError:
                continue
            raise ContainmentError("cannot verify an existing owned group incarnation")
        if current is not None and current != record.get("rootStart"):
            raise ContainmentError("owned process incarnation changed")
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def confirmed_records(records, group_confirmed):
    for record in records:
        if record["state"] in ("complete", "aborted"):
            continue
        if not isinstance(record.get("pid"), int) or record.get("pgid") != record["pid"]:
            return False
        current = process_start(record["pid"])
        if current is not None and current != record.get("rootStart"):
            return False
        if not group_confirmed({"platform": "posix", "pgid": record["pgid"]}):
            return False
    return True


def cleanup_confirmed(reference, group_confirmed):
    try:
        invocation = Invocation(Path(reference["directory"]), reference["token"], reference["run"], False)
        records = invocation.records()
        return (all(record["state"] in ("closing", "complete", "aborted") or record.get("closing")
                    for record in records) and confirmed_records(records, group_confirmed))
    except (OSError, ValueError, KeyError, TypeError, ContainmentError):
        return False
