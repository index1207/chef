"""Bounded CLI execution with cancellation and owned process-tree cleanup."""

import os
import signal
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

MAX_OUTPUT = 4 * 1024 * 1024


class Cancelled(RuntimeError):
    pass


class CleanupUncertain(RuntimeError):
    """Execution stopped without sufficient proof that its owned tree exited."""

    def __init__(self, message, details):
        super().__init__(message)
        self.details = dict(details)
        self.reason = "process-cleanup-unconfirmed"
        self.pid = details["pid"]
        self.owned_pids = tuple(details.get("ownedPids", [self.pid]))


def _process_start(process):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
        times = [wintypes.FILETIME() for _ in range(4)]
        if kernel.GetProcessTimes(int(process._handle), *(ctypes.byref(value) for value in times)):
            return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
        return None
    from chef.infrastructure import cli_containment
    return cli_containment.process_start(process.pid)


def _group_cleanup_confirmed(details):
    """Observe termination without signalling processes or trusting reused PIDs.

    A persisted Windows PID list cannot replace the lost job-object proof, so
    uncertain Windows cleanup is deliberately not cleared by this helper.
    """
    if not isinstance(details, dict) or details.get("platform") != "posix" or os.name != "posix":
        return False
    group = details.get("pgid")
    if not isinstance(group, int) or isinstance(group, bool) or group <= 0:
        return False
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        # Darwin reports EPERM for a group whose members all exited; the scan decides.
        if sys.platform != "darwin":
            return False
    except OSError:
        return False
    if sys.platform == "darwin":
        from chef.infrastructure import cli_containment
        return cli_containment.darwin_group_terminated(group)
    proc = Path("/proc")
    if not proc.is_dir():
        return False
    try:
        for entry in proc.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                fields = (entry / "stat").read_text().rpartition(")")[2].split()
            except FileNotFoundError:
                continue
            if int(fields[2]) == group and fields[0] != "Z":
                return False
    except (OSError, ValueError, IndexError):
        return False
    return True


def cleanup_confirmed(details):
    """Include every registered nested group when checking persisted cleanup."""
    if isinstance(details, dict) and details.get("container") is not None:
        from chef.infrastructure import cli_containment
        return cli_containment.cleanup_confirmed(details["container"], _group_cleanup_confirmed)
    return _group_cleanup_confirmed(details)


def _running_without_reaping(process):
    if os.name != "nt" and sys.platform == "darwin":
        from chef.infrastructure import cli_containment
        running = cli_containment.darwin_child_running(process.pid)
        if running is not None:
            return running
        info = cli_containment._darwin_process_info(process.pid)
        if info is None:
            raise cli_containment.ContainmentError("cannot observe owned process status")
        return info["status"] != 5
    if os.name != "nt" and hasattr(os, "WNOWAIT"):
        return os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None
    return process.poll() is None


class WindowsJob:
    """Assign a suspended child before it can create untracked descendants."""

    def __init__(self, process):
        import ctypes
        from ctypes import wintypes

        class Limits(ctypes.Structure):
            _fields_ = [("perProcess", ctypes.c_int64), ("perJob", ctypes.c_int64),
                        ("flags", wintypes.DWORD), ("minimum", ctypes.c_size_t),
                        ("maximum", ctypes.c_size_t), ("active", wintypes.DWORD),
                        ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                        ("scheduling", wintypes.DWORD)]

        class Counters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in
                        ("readOps", "writeOps", "otherOps", "readBytes", "writeBytes", "otherBytes")]

        class Extended(ctypes.Structure):
            _fields_ = [("limits", Limits), ("io", Counters), ("processMemory", ctypes.c_size_t),
                        ("jobMemory", ctypes.c_size_t), ("peakProcess", ctypes.c_size_t),
                        ("peakJob", ctypes.c_size_t)]

        class Accounting(ctypes.Structure):
            _fields_ = [(name, ctypes.c_int64) for name in ("user", "kernel", "periodUser", "periodKernel")] + [
                (name, wintypes.DWORD) for name in ("faults", "total", "active", "terminated")]

        self.accounting = Accounting
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        self.kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.kernel.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                         wintypes.DWORD, ctypes.c_void_p]
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise OSError(ctypes.get_last_error(), "cannot create worker job")
        value = Extended()
        value.limits.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if (not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(value), ctypes.sizeof(value))
                or not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle))):
            error = ctypes.get_last_error()
            self.close()
            raise OSError(error, "cannot contain worker process tree")
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
        ntdll.NtResumeProcess.restype = ctypes.c_long
        if ntdll.NtResumeProcess(int(process._handle)) != 0:
            self.close()
            raise OSError("cannot resume contained worker")

    def terminate(self, timeout=5):
        """Keep the job handle until the kernel confirms zero active members."""
        import ctypes

        if not self.kernel.TerminateJobObject(self.handle, 1):
            raise OSError(ctypes.get_last_error(), "cannot terminate owned process job")
        deadline = time.monotonic() + timeout
        while True:
            accounting = self.accounting()
            if not self.kernel.QueryInformationJobObject(self.handle, 1, ctypes.byref(accounting),
                                                         ctypes.sizeof(accounting), None):
                raise OSError(ctypes.get_last_error(), "cannot confirm owned process job termination")
            if accounting.active == 0:
                return
            if time.monotonic() >= deadline:
                raise TimeoutError("owned process job did not terminate before cleanup deadline")
            time.sleep(0.01)

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def run(argv, prompt, *, cwd, env, timeout, cancelled=None, on_start=None, complete=None,
        executable=None, allow_raw_command=False, text=True, merge_stderr=False):
    """Return capped UTF-8 output only after contained descendants are terminated.

    Only the trusted Windows slot runner opts into CreateProcess command-line
    strings and its existing executable override. Worker/provider argv stays
    literal and retains the shell-shim checks by default.
    """
    if timeout <= 0:
        raise ValueError("worker timeout must be positive")
    if type(text) is not bool or type(merge_stderr) is not bool:
        raise ValueError("process output options must be booleans")
    if type(allow_raw_command) is not bool:
        raise ValueError("allow_raw_command must be a boolean")
    if allow_raw_command:
        if os.name != "nt" or not isinstance(argv, (str, list, tuple)) or not argv:
            raise ValueError("raw commands are reserved for trusted Windows runners")
    else:
        if not isinstance(argv, (list, tuple)) or not argv or executable is not None:
            raise ValueError("worker CLI execution requires a literal argument array")
        argv = literal_command(argv)
    options = {"creationflags": 0x08000004} if os.name == "nt" else {"start_new_session": True}
    container = None
    def spawn(environment):
        return subprocess.Popen(argv, cwd=cwd, env=environment, executable=executable, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
                                **options)
    if os.name == "nt":
        process = spawn(env)
    else:
        from chef.infrastructure import cli_containment
        process = None
        safely_aborted = False
        try:
            with cli_containment.spawning(env) as (container, environment, commit, abort):
                try:
                    process = spawn(environment)
                except OSError:
                    abort()
                    safely_aborted = True
                    raise
                commit(process.pid)
        except BaseException as error:
            if safely_aborted:
                container.discard()
                raise
            if container is None:
                raise
            details = {"reason": "process-cleanup-unconfirmed", "platform": "posix",
                       "pid": process.pid if process is not None else 0,
                       "rootStart": _process_start(process) if process is not None else None,
                       "ownedPids": [process.pid] if process is not None else [], "complete": False,
                       "container": container.reference()}
            if process is not None:
                details["pgid"] = process.pid
                try:
                    cli_containment.signal_groups([{"state": "running", "pid": process.pid,
                        "pgid": process.pid, "rootStart": details["rootStart"]}])
                    process.wait(timeout=1)
                except (OSError, RuntimeError, subprocess.TimeoutExpired):
                    pass
            raise CleanupUncertain("Cannot confirm owned spawn registration: " + str(error), details) from error
    job = None
    threads = []
    stream_threads = {}
    output = [bytearray(), bytearray()]
    truncated = threading.Event()
    stopped = False
    cleanup_failure = None
    details = {"reason": "process-cleanup-unconfirmed", "platform": os.name, "pid": process.pid,
               "rootStart": _process_start(process), "ownedPids": [process.pid], "complete": False}
    if os.name != "nt":
        details["pgid"] = process.pid
        details["container"] = container.reference()

    def drain(stream, index):
        try:
            while chunk := stream.read1(8192):
                room = MAX_OUTPUT - len(output[index])
                output[index].extend(chunk[:max(0, room)])
                if len(chunk) > room:
                    truncated.set()
        finally:
            stream.close()

    def feed():
        try:
            process.stdin.write(prompt.encode("utf-8"))
            process.stdin.flush()
            if complete is None:
                process.stdin.close()
        except (OSError, ValueError):
            pass
        finally:
            if cleanup_failure is not None:
                try:
                    process.stdin.close()
                except (OSError, ValueError):
                    pass

    def stop():
        nonlocal stopped, cleanup_failure
        if cleanup_failure is not None:
            raise cleanup_failure
        if stopped:
            return
        try:
            if job is not None:
                job.terminate()
            elif container is not None:
                records = container.begin_close()
                details["ownedPids"] = sorted(record["pid"] for record in records if "pid" in record)
                cli_containment.signal_groups(records, _group_cleanup_confirmed)
            elif process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            if os.name != "nt":
                deadline = time.monotonic() + 5
                while not cli_containment.confirmed_records(records, _group_cleanup_confirmed):
                    if time.monotonic() >= deadline:
                        raise TimeoutError("owned process group did not terminate before cleanup deadline")
                    time.sleep(0.01)
                container.complete()
            deadline = time.monotonic() + 2
            for thread in threads:
                thread.join(timeout=max(0, deadline - time.monotonic()))
            if any(thread.is_alive() for thread in threads):
                raise RuntimeError("owned descendants retained output pipes")
            stopped = True
            if container is not None:
                container.discard()
        except Exception as error:
            if container is not None:
                try:
                    cli_containment.signal_groups([{"state": "running", "pid": process.pid,
                        "pgid": process.pid, "rootStart": details["rootStart"]}])
                    process.wait(timeout=1)
                except (OSError, RuntimeError, subprocess.TimeoutExpired):
                    pass
            cleanup_failure = CleanupUncertain("Cannot confirm owned process cleanup: " + str(error), details)
            raise cleanup_failure from error
        finally:
            if job is not None:
                job.close()

    try:
        if os.name == "nt":
            job = WindowsJob(process)
        if on_start:
            on_start(process.pid)
        for index, stream in enumerate((process.stdout, process.stderr)):
            if stream is None:
                continue
            thread = threading.Thread(target=drain, args=(stream, index), daemon=True)
            thread.start()
            threads.append(thread)
            stream_threads[stream] = thread
        writer = threading.Thread(target=feed, daemon=True)
        writer.start()
        threads.append(writer)
        stream_threads[process.stdin] = writer
        deadline = time.monotonic() + timeout
        while _running_without_reaping(process):
            if complete and complete(bytes(output[0])):
                break
            if cancelled and cancelled():
                raise Cancelled("worker cancelled or ownership lost")
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(argv, timeout)
            if os.name != "nt" and (sys.platform == "darwin" or hasattr(os, "WNOWAIT")):
                time.sleep(min(0.1, max(0, deadline - time.monotonic())))
            else:
                try:
                    process.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    pass
        stop()
        if truncated.is_set():
            raise RuntimeError("worker output exceeded size limit")
        captured = ([value.decode("utf-8", "replace") for value in output] if text
                    else [bytes(value) for value in output])
        return subprocess.CompletedProcess(argv, process.returncode, *captured)
    finally:
        try:
            stop()
        finally:
            for stream in (process.stdin, process.stdout, process.stderr):
                thread = stream_threads.get(stream)
                if stream is not None and (thread is None or not thread.is_alive()):
                    stream.close()


def literal_command(argv):
    """Bypass the npm cmd shim so role text never becomes cmd.exe syntax."""
    executable = Path(argv[0])
    if os.name != "nt" or executable.suffix.lower() not in (".cmd", ".bat", ".ps1"):
        return argv
    script = executable.parent / "node_modules/@openai/codex/bin/codex.js"
    node = executable.parent / "node.exe"
    if not node.is_file():
        resolved = shutil.which("node")
        node = Path(resolved) if resolved else node
    if (executable.stem.lower() == "codex" and node.is_absolute() and node.is_file()
            and node.suffix.lower() == ".exe" and script.is_file()):
        return [str(node), str(script), *argv[1:]]
    raise ValueError("worker CLI shell shim requires a directly executable installation")
