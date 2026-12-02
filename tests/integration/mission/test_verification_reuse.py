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
