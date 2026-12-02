"""Reuse stays valid until an input or the command itself changes."""
import json
import sys

from tests.support import open_mission, verify_mission


def test_input_change_invalidates_reuse(tmp_path, monkeypatch):
    root, folder, _ = open_mission(tmp_path, monkeypatch)
    code, first = verify_mission(root, folder)
    assert code == 0 and (root / "runs").read_text(encoding="utf-8") == "x"
    assert verify_mission(root, folder) == (0, first)
    assert (root / "runs").read_text(encoding="utf-8") == "x"
    (root / "src.py").write_text("value = 2\n", encoding="utf-8")
    second = verify_mission(root, folder)[1]
    assert second != first
    assert (root / "runs").read_text(encoding="utf-8") == "xx"


def test_command_change_invalidates_reuse(tmp_path, monkeypatch):
    root, folder, plan = open_mission(tmp_path, monkeypatch)
    code, first = verify_mission(root, folder)
    assert code == 0
    other = root / "other.py"
    other.write_text("from pathlib import Path\nPath('runs').write_text('y')\n", encoding="utf-8")
    plan["commands"][0]["argv"] = [sys.executable, str(other)]
    plan["commands"][0]["outputs"] = []
    plan["inputs"] = ["src.py", "other.py"]
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    changed = verify_mission(root, folder)
    assert changed[0] == 0 and changed[1] != first
    assert (root / "runs").read_text(encoding="utf-8") == "y"


def test_environment_change_invalidates_reuse(tmp_path, monkeypatch):
    root, folder, plan = open_mission(tmp_path, monkeypatch)
    code, first = verify_mission(root, folder)
    assert code == 0
    plan["environment"]["target"] = "other"
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    second = verify_mission(root, folder)
    assert second[0] == 0 and second[1] != first
    assert (root / "runs").read_text(encoding="utf-8") == "xx"


def test_failed_not_cached_and_guard_blocked_command_never_runs(tmp_path, monkeypatch):
    root, folder, plan = open_mission(tmp_path, monkeypatch)
    plan["commands"][0]["argv"] = [sys.executable, "-c", "raise SystemExit(7)"]
    plan["commands"][0]["reusable"] = False
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    first_code, first = verify_mission(root, folder)
    assert first_code == 1
    assert verify_mission(root, folder)[1] != first
    plan["commands"][0]["argv"] = [sys.executable, "-c", "from pathlib import Path; Path('runs').write_text('BAD')", "submit"]
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    assert mission_state_verify(root) == 1
    assert not (root / "runs").exists()


def test_nonreusable_and_force_rerun(tmp_path, monkeypatch):
    root, folder, plan = open_mission(tmp_path, monkeypatch)
    plan["commands"] = [
        {"id": "build", "argv": plan["commands"][0]["argv"], "outputs": [], "timeoutSeconds": 10},
        {"id": "check", "argv": [sys.executable, "-c", "raise SystemExit(7)"], "reusable": True, "outputs": [], "timeoutSeconds": 10},
    ]
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    assert verify_mission(root, folder)[0] == 1
    assert verify_mission(root, folder)[0] == 1
    assert (root / "runs").read_text(encoding="utf-8") == "xx"
    plan["commands"][0]["reusable"] = True
    plan["commands"][1]["argv"] = [sys.executable, "-c", "pass"]
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    assert mission_state_verify(root) == 0
    assert mission_state_verify(root, "--force") == 0
    assert (root / "runs").read_text(encoding="utf-8") == "xxxx"


def test_missing_output_is_rejected(tmp_path, monkeypatch):
    root, folder, plan = open_mission(tmp_path, monkeypatch)
    plan["commands"][0]["outputs"] = ["missing-artifact.txt"]
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    assert verify_mission(root, folder)[0] == 1


def mission_state_verify(root, *extra):
    from chef.mission import state as mission_state
    return mission_state.main(["verify", "M1", "--plan", str(root / "plan.json"), *extra])
