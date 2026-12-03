"""Trusted beforeRun commands use the common owned-process boundary."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from chef.infrastructure import cli_process, locking
from chef.slots import commands, execution
from chef.slots.models import Step
from chef.workers import admission


@pytest.fixture
def setup(tmp_path, monkeypatch):
    project = tmp_path / "sample workspace"
    project.mkdir()
    monkeypatch.setattr(admission.user_config, "path", lambda: tmp_path / "preferences/config.json")
    monkeypatch.setenv("CHEF_WORKERS_HOME", str(tmp_path / "workers"))
    config = SimpleNamespace(
        rows_path=str(tmp_path / "rows.tsv"), vcs=SimpleNamespace(executable=sys.executable),
        timing_path=lambda name, namespace: str(tmp_path / (name + "-" + namespace + ".tsv")),
        slot_path=lambda name: str(project),
    )

    def step(code, *, name="example", group=0, ok=(0,), command=None):
        return Step(name, command or [sys.executable, "-B", "-c", code], str(project), group, False,
                    list(ok), "", str(tmp_path / (name + ".log")))

    return SimpleNamespace(root=tmp_path, project=project, config=config, step=step)


def test_before_run_normal_exit_stops_descendants_before_admission_returns(setup):
    child = setup.root / "child-pid.json"
    late = setup.root / "late-write.txt"
    code = ("import json, pathlib, subprocess, sys; "
            "p=subprocess.Popen([sys.executable,'-B','-c',"
            + repr("import pathlib,time; time.sleep(20); pathlib.Path(" + repr(str(late)) + ").write_text('late')")
            + "],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); "
            + "pathlib.Path(" + repr(str(child)) + ").write_text(json.dumps(p.pid)); print('ready',flush=True)")
    setup.config.before_run_steps = lambda *args: [setup.step(code)]
    assert commands.before_run_failure(setup.config, "sample", "prepare", "") == ""
    assert not locking.process_alive(json.loads(child.read_text()))
    assert not late.exists()
    assert "ready" in (setup.root / "example.log").read_text(encoding="utf-8")
    assert not admission._operation_path(setup.project).exists()


def test_before_run_timeout_is_not_accepted_by_ok_exit_and_cleans_children(setup, monkeypatch):
    child = setup.root / "timed-child.json"
    code = ("import json,pathlib,subprocess,sys,time; "
            "p=subprocess.Popen([sys.executable,'-B','-c','import time; time.sleep(20)'],"
            "stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); "
            "pathlib.Path(" + repr(str(child)) + ").write_text(json.dumps(p.pid)); time.sleep(20)")
    monkeypatch.setattr(execution, "BEFORE_RUN_TIMEOUT", 1.5)
    step = setup.step(code, ok=(0, 124))
    setup.config.before_run_steps = lambda *args: [step]
    failure = commands.before_run_failure(setup.config, "sample", "prepare", "")
    assert "124" in failure
    assert child.is_file(), "the timeout test must actually start the descendant"
    assert not locking.process_alive(json.loads(child.read_text()))
    assert not admission._operation_path(setup.project).exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows CreateProcess command-line compatibility")
def test_trusted_windows_raw_command_and_executable_override_are_preserved(setup, monkeypatch):
    monkeypatch.setattr(execution, "child_env", lambda *args: {**os.environ, "PATH": os.environ.get("PATH", "") + ";"})
    monkeypatch.setattr(execution, "windows_executable", lambda command, search: sys.executable)
    code = "import sys; sys.stdout.buffer.write(('sample '+sys.argv[1]).encode('cp949'))"
    raw = subprocess.list2cmdline(["an-executable-alias", "-B", "-c", code, "한글"])
    result = execution.Runner(setup.config, "beforeRun").run_step("sample", setup.step("", command=raw))
    assert result.ok
    assert Path(result.out).read_bytes() == "sample 한글".encode("cp949")


def test_before_run_preserves_raw_combined_output(setup):
    code = "import os; os.write(1,b'\\xffout\\n'); os.write(2,b'err\\n'); os.write(1,b'end\\n')"
    result = execution.Runner(setup.config, "beforeRun").run_step("sample", setup.step(code))
    assert result.ok
    assert Path(result.out).read_bytes() == b"\xffout\nerr\nend\n"


def test_worker_processes_do_not_implicitly_accept_raw_command_lines(setup):
    with pytest.raises(ValueError, match="literal argument array"):
        cli_process.run(subprocess.list2cmdline([sys.executable, "-c", "print('example')"]), "",
                        cwd=str(setup.project), env=os.environ.copy(), timeout=3)


def test_other_slot_namespaces_keep_the_existing_subprocess_contract(setup, monkeypatch):
    captured = []

    def run(command, **kwargs):
        captured.append((command, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(execution.subprocess, "run", run)
    monkeypatch.setattr(execution.cli_process, "run", lambda *args, **kwargs: pytest.fail("prepare used the new beforeRun path"))
    result = execution.Runner(setup.config).run_step("sample", setup.step("print('example')"))
    assert result.ok
    assert captured[0][1]["stdin"] == subprocess.DEVNULL


def test_parallel_before_run_errors_preserve_every_uncertain_cleanup(setup, monkeypatch):
    def execute(self, step):
        details = {"pid": 123 if step.id == "first" else 456, "platform": "nt", "complete": False}
        raise cli_process.CleanupUncertain("example cleanup uncertainty", details)

    monkeypatch.setattr(execution.Runner, "execute", execute)
    setup.config.before_run_steps = lambda *args: [setup.step("", name="first"), setup.step("", name="second")]
    with pytest.raises(cli_process.CleanupUncertain):
        commands.before_run_failure(setup.config, "sample", "prepare", "")
    value = json.loads(admission._operation_path(setup.project).read_text())
    assert value["cleanup"]["ownedPids"] == [123, 456]
    assert len(value["cleanup"]["groups"]) == 2
    with pytest.raises(ValueError, match="cleanup is unconfirmed"):
        with admission.lease(setup.project):
            pytest.fail("uncertain beforeRun cleanup was ignored")


def test_an_ordinary_parallel_error_cannot_hide_uncertain_cleanup(setup, monkeypatch):
    def execute(self, step):
        if step.id == "first":
            raise ValueError("example argument failure")
        raise cli_process.CleanupUncertain("example cleanup uncertainty", {"pid": 456, "platform": "nt"})

    monkeypatch.setattr(execution.Runner, "execute", execute)
    setup.config.before_run_steps = lambda *args: [setup.step("", name="first"), setup.step("", name="second")]
    with pytest.raises(cli_process.CleanupUncertain):
        commands.before_run_failure(setup.config, "sample", "prepare", "")
    value = json.loads(admission._operation_path(setup.project).read_text())
    assert value["cleanup"]["pid"] == 456


def test_before_run_records_its_operation_on_the_lease_thread(setup, monkeypatch):
    def execute(self, step):
        assert admission._operation_path(setup.project).is_file()
        return 0

    monkeypatch.setattr(execution.Runner, "execute", execute)
    setup.config.before_run_steps = lambda *args: [setup.step("")]
    assert commands.before_run_failure(setup.config, "sample", "prepare", "") == ""
    assert not admission._operation_path(setup.project).exists()
