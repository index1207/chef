"""Shared setup for the short contract suite."""
import json
import sys
from pathlib import Path

from chef.guards import mission as mission_guard
from chef.mission import state as mission_state

from tests.paths import REPO_ROOT

GUARD_COMMANDS = REPO_ROOT / "tests/fixtures/guard_commands.json"
SAMPLE_ADAPTER = REPO_ROOT / "tests/fixtures/sample-adapter.json"
INSTALL_PATHS = REPO_ROOT / "tests/fixtures/install_paths.json"


def isolate(monkeypatch, tmp_path):
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.setenv("HAN_ADAPTERS_DIR", str(tmp_path / "no-registry"))


def load_guard_commands():
    return json.loads(GUARD_COMMANDS.read_text(encoding="utf-8"))


def each_guard_command():
    """Yield every command in the guard corpus. New list entries run automatically."""
    payload = load_guard_commands()
    for name, commands in payload.items():
        tool = "PowerShell" if name.lower().startswith("powershell") else "Bash"
        expect_deny = name.lower().endswith("deny")
        for command in commands:
            yield name, tool, expect_deny, command


def command_reason(adapter, command, tool="Bash"):
    verdict = mission_guard.judge_command(adapter, command, tool)
    return verdict.reason if verdict.denied else ""


def open_mission(tmp_path, monkeypatch):
    isolate(monkeypatch, tmp_path)
    root = tmp_path / "project"
    adapter = root / ".claude/orchestrator"
    adapter.mkdir(parents=True)
    (adapter / "adapter.json").write_text(json.dumps({
        "schema": 1,
        "paths": {"stateDir": "state"},
        "verify": {"grades": ["pytest-pass"]},
        "guard": {"deny": [{"pattern": r"\bsubmit\b", "reason": "submit 금지"}]},
    }), encoding="utf-8")
    state = root / "state"
    state.mkdir()
    (state / "ACTIVE").write_text('{"id":"m1","session":"s1"}', encoding="utf-8")
    monkeypatch.chdir(root)
    assert mission_state.main(["init"]) == 0
    assert mission_state.main([
        "unit", "add", "M1", "--goal", "계약", "--files", "src.py", "--done", "동작 보존",
        "--verify", "verify", "--timebox", "60", "--forbid", "submit",
    ]) == 0
    assert mission_state.main(["unit", "set", "M1", "--status", "doing"]) == 0
    (root / "src.py").write_text("value = 1\n", encoding="utf-8")
    script = root / "check.py"
    script.write_text(
        "from pathlib import Path\n"
        "p=Path('runs')\n"
        "p.write_text(p.read_text()+'x' if p.exists() else 'x')\n",
        encoding="utf-8",
    )
    plan = {
        "grade": "pytest-pass",
        "inputs": ["src.py", "check.py"],
        "environment": {"target": "test"},
        "commands": [{"id": "check", "argv": [sys.executable, str(script)], "reusable": True,
                      "outputs": [], "timeoutSeconds": 10}],
    }
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    return root, state / "m1", plan


def verify_mission(root, folder):
    code = mission_state.main(["verify", "M1", "--plan", str(root / "plan.json")])
    latest = json.loads((folder / "verification/M1.latest.json").read_text(encoding="utf-8"))
    return code, Path(latest["receipt"])


from contextlib import contextmanager


@contextmanager
def scenario(contract, row):
    """Keep a contract row ID on every failure in an explicit scenario table."""
    try:
        yield
    except Exception as error:
        error.add_note(f"contract={contract}; scenario={row!r}")
        raise
