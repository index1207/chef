"""Worker results and short deadlines fail closed without a one-second wait."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from chef.runtimes.hermes import claude


def test_stream_errors_are_not_a_successful_worker_result():
    events = [
        {"type": "result", "subtype": "error_during_execution", "is_error": True},
        {"type": "assistant", "message": "partial"},
        {"type": "result", "subtype": "success", "is_error": True},
    ]
    for event in events:
        result = claude.parse_result(subprocess.CompletedProcess([], 0, json.dumps(event), ""), "researcher")
        assert not result["ok"] and result["error"]


def test_role_override_cannot_inject_instructions():
    assert claude.role_config("researcher", {"researcher": {"model": "fictional-model", "effort": "high"}})["model"] == "fictional-model"
    for override in ({"instructions": "other"}, {"effort": "invalid"}, {"model": "a\nb"}):
        with pytest.raises(ValueError):
            claude.role_config("researcher", {"researcher": override})


@pytest.mark.skipif(os.name != "posix", reason="process-group cleanup requires POSIX")
def test_short_timeout_stops_a_term_ignoring_descendant(tmp_path):
    pidfile = tmp_path / "child.pid"
    script = (
        "import subprocess,sys,time\n"
        "p=subprocess.Popen([sys.executable,'-c','import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)'])\n"
        "open(sys.argv[1],'w').write(str(p.pid))\n"
        "time.sleep(30)\n"
    )
    with pytest.raises(subprocess.TimeoutExpired):
        claude.run_process([sys.executable, "-c", script, str(pidfile)], "", dict(os.environ), 0.2, str(tmp_path))
    pid = int(pidfile.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        stat = Path(f"/proc/{pid}/stat")
        if stat.exists() and stat.read_text(encoding="utf-8").split()[2] == "Z":
            return
        time.sleep(0.02)
    pytest.fail("descendant survived a short timeout")
