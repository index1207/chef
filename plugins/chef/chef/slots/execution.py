"""slots / execution."""

import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

from chef.infrastructure.locking import FileLock, LockBusy
from chef.infrastructure import cli_process
from chef.infrastructure.process import child_env
from chef.slots.models import StepResult
from chef.slots.storage import Rows

EXCLUSIVE_LOCK_TIMEOUT = 30 * 60
BEFORE_RUN_TIMEOUT = 300


class BeforeRunTimeout(RuntimeError):
    pass


def windows_executable(command, search_path):
    # CreateProcess does not use the child environment to find its executable.
    if isinstance(command, str):
        match = re.match(r'^\s*(?:"([^"]+)"|(\S+))', command)
        name = (match[1] or match[2]) if match else ""
    else:
        name = command[0]
    if name and not os.path.dirname(name):
        return shutil.which(name, path=search_path)
    return None


class Runner:
    def __init__(self, config, namespace=""):
        self.config = config
        self.namespace = namespace
        self.rows = Rows(config.rows_path)
        self.say_lock = threading.Lock()
        self.timing_lock = threading.Lock()

    def say(self, text):
        with self.say_lock:
            print(text, file=sys.stderr, flush=True)

    def execute(self, step):
        os.makedirs(os.path.dirname(step.out), exist_ok=True)
        argv = step.command
        if isinstance(argv, str) and os.name != "nt":
            argv = shlex.split(argv)
        environment = child_env(step.cwd, self.config.vcs.executable)
        executable = None
        if os.name == "nt" and environment["PATH"] != os.environ.get("PATH"):
            executable = windows_executable(argv, environment["PATH"])
        with open(step.out, "wb") as out:
            if self.namespace == "beforeRun":
                return self.execute_contained(step, argv, environment, executable, out)
            try:
                return subprocess.run(
                    argv,
                    cwd=step.cwd or None,
                    env=environment,
                    executable=executable,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                ).returncode
            except OSError as e:
                out.write(f"실행 실패: {e}\n".encode("utf-8"))
                return 127

    def execute_contained(self, step, argv, environment, executable, out):
        try:
            result = cli_process.run(argv, "", cwd=step.cwd or None, env=environment,
                                     timeout=BEFORE_RUN_TIMEOUT, executable=executable,
                                     allow_raw_command=os.name == "nt", text=False, merge_stderr=True)
        except cli_process.CleanupUncertain as error:
            out.write((str(error) + "\n").encode("utf-8", "replace"))
            raise
        except subprocess.TimeoutExpired as error:
            out.write(f"beforeRun 실행 제한 시간 초과: {BEFORE_RUN_TIMEOUT}s\n".encode("utf-8"))
            raise BeforeRunTimeout("beforeRun execution timed out") from error
        except (OSError, ValueError, RuntimeError) as error:
            out.write(f"실행 실패: {error}\n".encode("utf-8", "replace"))
            return 127
        out.write(result.stdout)
        out.write(result.stderr)
        return result.returncode

    def record_timing(self, name, step_id, started, seconds, code):
        path = self.config.timing_path(name, self.namespace)
        with self.timing_lock:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8", newline="\n") as f:
                f.write(f"{started}\t{step_id}\t{seconds:.1f}\t{code}\n")

    def run_step(self, name, step):
        def timed():
            started = datetime.now().isoformat(timespec="seconds")
            begin = time.monotonic()
            try:
                code = self.execute(step)
            except BeforeRunTimeout:
                return started, time.monotonic() - begin, 124, False
            return started, time.monotonic() - begin, code, True

        try:
            if step.exclusive:
                with FileLock(self.config.exclusive_lock_path, "exclusive 단계", EXCLUSIVE_LOCK_TIMEOUT):
                    started, seconds, code, completed = timed()
            else:
                started, seconds, code, completed = timed()
        except LockBusy as e:
            os.makedirs(os.path.dirname(step.out), exist_ok=True)
            with open(step.out, "w", encoding="utf-8") as f:
                f.write(f"{e}\n")
            started, seconds, code, completed = datetime.now().isoformat(timespec="seconds"), 0.0, 126, True
        self.record_timing(name, step.id, started, seconds, code)
        result = StepResult(step.id, code, seconds, completed and code in step.ok_exit, step.out, step.log)
        self.say(f"[{name}] {step.id} {'ok' if result.ok else 'FAIL'} {seconds:.1f}s")
        return result

    def run_steps(self, name, steps):
        done = []
        for group in sorted({step.group for step in steps}):
            batch = [step for step in steps if step.group == group]
            def execute(step):
                try:
                    return self.run_step(name, step)
                except BaseException as error:
                    if self.namespace != "beforeRun":
                        raise
                    return error
            with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                results = list(pool.map(execute, batch))
            uncertain = [item for item in results if isinstance(item, cli_process.CleanupUncertain)]
            if len(uncertain) > 1:
                details = {"pid": uncertain[0].pid, "platform": "multiple", "complete": False,
                           "ownedPids": sorted({pid for error in uncertain for pid in error.owned_pids}),
                           "groups": [error.details for error in uncertain]}
                raise cli_process.CleanupUncertain("multiple beforeRun process cleanups are unconfirmed", details)
            if uncertain:
                raise uncertain[0]
            errors = [item for item in results if isinstance(item, BaseException)]
            if errors:
                raise errors[0]
            done.extend(results)
            if not all(result.ok for result in results):
                break
        return done
