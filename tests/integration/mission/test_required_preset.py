"""The active project adapter sets the minimum plan and evidence for completion."""

from copy import deepcopy
import json
import sys

from chef.mission import state
from tests.support import open_mission, verify_mission


def test_required_preset_uses_current_policy_and_inputs(tmp_path, monkeypatch, capsys):
    root, folder, plan = open_mission(tmp_path, monkeypatch)
    adapter_path = root / ".claude/orchestrator/adapter.json"
    adapter = json.loads(adapter_path.read_text(encoding="utf-8"))
    settings = adapter["verify"]
    plan_path = root / "plan.json"
    evidence = root / "review.md"
    evidence.write_text("Reviewed the example verification.", encoding="utf-8")

    def cli(*args):
        capsys.readouterr()
        code = state.main(list(args), unified=True)
        text = capsys.readouterr()
        return code, text.out + text.err

    def review(receipt):
        code, text = cli("review", "M1", "--receipt", str(receipt), "--evidence", str(evidence),
                         "--reviewer", "example-reviewer", "--kind", "unit", "--status", "clean")
        assert code == 0, text
        pointer = folder / "verification/M1.review.latest.json"
        return json.loads(pointer.read_text(encoding="utf-8"))["review"]

    def complete(receipt, current_review):
        return cli("complete", "M1", "--receipt", str(receipt), "--review", current_review,
                   "--done-evidence", "checked")

    def write_adapter():
        adapter_path.write_text(json.dumps(adapter), encoding="utf-8")

    result, optional = verify_mission(root, folder)
    assert result == 0
    optional_review = review(optional)

    settings.update(requiredPreset="baseline", planPresets={"baseline": plan})
    write_adapter()
    code, text = complete(optional, optional_review)
    assert code == 1 and "검증 정책이 바뀜" in text

    for field in ("commands", "inputs", "environment"):
        weakened = deepcopy(plan)
        if field == "commands":
            weakened[field][0]["argv"] = [sys.executable, "-c", "pass"]
        elif field == "inputs":
            weakened[field].remove("src.py")
        else:
            weakened[field]["target"] = "different"
        plan_path.write_text(json.dumps(weakened), encoding="utf-8")
        code, output = cli("preflight", "M1", "--plan", str(plan_path))
        assert code == 1 and json.loads(output)["failure"]["category"] == "required_preset", output
        assert cli("plan", "save", "M1", "--input", str(plan_path))[0] == 1
        status, receipt = verify_mission(root, folder)
        assert status == 1 and json.loads(receipt.read_text(encoding="utf-8"))["steps"] == []

    assert json.loads(cli("plan", "presets")[1])["requiredPreset"] == "baseline"
    assert json.loads(cli("plan", "template", "M1")[1].split("등록 전", 1)[0])["commands"] == plan["commands"]
    (root / "extra.txt").write_text("extra case", encoding="utf-8")
    extended = {**plan, "inputs": [*plan["inputs"], "extra.txt"], "commands": [
        *plan["commands"], {"id": "extra", "argv": [sys.executable, "-c", "pass"]},
    ]}
    plan_path.write_text(json.dumps(extended), encoding="utf-8")
    assert cli("preflight", "M1", "--plan", str(plan_path))[0] == 0
    assert cli("plan", "save", "M1", "--preset", "baseline")[0] == 0
    assert cli("verify", "M1")[0] == 0
    pointer = folder / "verification/M1.latest.json"
    current = json.loads(pointer.read_text(encoding="utf-8"))["receipt"]
    current_review = review(current)

    settings["planPresets"]["baseline"] = {**plan, "environment": {"target": "updated"}}
    write_adapter()
    code, text = complete(current, current_review)
    assert code == 1 and "검증 정책이 바뀜" in text
    del settings["requiredPreset"]
    write_adapter()
    code, text = complete(current, current_review)
    assert code == 1 and "검증 정책이 바뀜" in text

    settings.update(requiredPreset="baseline", planPresets={"baseline": plan})
    write_adapter()
    (root / "src.py").write_text("value = 2\n", encoding="utf-8")
    code, text = complete(current, current_review)
    assert code == 1 and "검증 후 입력" in text

    (root / "check.py").write_text("raise SystemExit(7)\n", encoding="utf-8")
    assert cli("verify", "M1")[0] == 1
    failed = json.loads(pointer.read_text(encoding="utf-8"))["receipt"]
    assert complete(failed, current_review)[0] == 1

    (root / "check.py").write_text("print('check passed')\n", encoding="utf-8")
    assert cli("verify", "M1")[0] == 0
    current = json.loads(pointer.read_text(encoding="utf-8"))["receipt"]
    assert complete(current, review(current))[0] == 0
