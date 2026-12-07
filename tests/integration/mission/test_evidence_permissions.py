"""A protected run must use a trusted mission directory and publication path."""

import json
import os
import shutil
import sys

import pytest

from chef.cli import distill
from chef.mission import state
from chef.verification import evidence_access, receipts
from chef.verification.contracts import VerificationError
from tests.support import open_mission


def test_protected_evidence_rejects_workspace_state_before_running(tmp_path, monkeypatch, capsys):
    root, folder, _ = open_mission(tmp_path, monkeypatch)
    adapter_path = root / ".claude/orchestrator/adapter.json"
    adapter = json.loads(adapter_path.read_text(encoding="utf-8"))
    adapter["verify"]["evidenceProtection"] = "os-owner"
    adapter_path.write_text(json.dumps(adapter), encoding="utf-8")
    assert state.main(["verify", "M1", "--plan", str(root / "plan.json")]) == 1
    assert "outside the workspace" in capsys.readouterr().err
    assert not (root / "runs").exists()
    assert not (folder / "verification").exists()


@pytest.mark.skipif(sys.platform != "linux", reason="exercises Linux owner, mode and output handle checks")
def test_protected_evidence_writes_owner_only_and_binds_receipt_paths(tmp_path, monkeypatch, capsys):
    root, folder, _ = open_mission(tmp_path, monkeypatch)
    private = tmp_path / "private-state"
    shutil.move(folder.parent, private)
    private.chmod(0o700)
    folder = private / folder.name
    adapter_path = root / ".claude/orchestrator/adapter.json"
    adapter = json.loads(adapter_path.read_text(encoding="utf-8"))
    adapter["paths"]["stateDir"] = str(private)
    settings = adapter["verify"]
    settings["evidenceProtection"] = "os-owner"
    adapter_path.write_text(json.dumps(adapter), encoding="utf-8")
    script_path = root / "check.py"
    script_path.write_text(
        "from pathlib import Path\n"
        "import os\n"
        "assert '/verification/' not in os.readlink('/proc/self/fd/1')\n"
        "if Path('src.py').read_text().strip() != 'value = 1':\n"
        "    raise SystemExit('expected example value')\n"
        "print('sample passed')\n", encoding="utf-8",
    )

    assert state.main(["verify", "M1", "--plan", str(root / "plan.json")]) == 0
    path, receipt = receipts.latest_receipt(folder, "M1", project=root, settings=settings)
    evidence = evidence_access.directory(root, folder, settings)
    for file in (evidence / "M1.latest.json", evidence / os.path.basename(path), evidence / os.path.basename(receipt["log"])):
        assert file.stat().st_mode & 0o777 == 0o600
    receipts.validate_latest(folder, "M1", path, project=root, settings=settings)
    receipts.validate_receipt(root, folder, "M1", receipt, settings=settings)

    external = root / "copy.log"
    shutil.copyfile(receipt["log"], external)
    with pytest.raises(VerificationError, match="protected verification directory"):
        receipts.validate_receipt(root, folder, "M1", {**receipt, "log": str(external)}, settings=settings)

    (root / "src.py").write_text("value = 2\n", encoding="utf-8")
    assert state.main(["verify", "M1", "--plan", str(root / "plan.json")]) == 1
    violation, _ = receipts.latest_receipt(folder, "M1", project=root, settings=settings)
    proof = ["check-proof", "--project", str(root), "--violation", violation, "--check", "check", "--fixture", "src.py",
             "--violation-exit", "1", "--diagnostic", "expected example value"]
    capsys.readouterr()
    assert distill.main([*proof, "--normal", path]) == 0
    assert json.loads(capsys.readouterr().out)["evidenceProtection"] == "os-owner"
    copied = root / "copied-receipt.json"
    shutil.copyfile(path, copied)
    assert distill.main([*proof, "--normal", str(copied)]) == 1

    evidence.chmod(0o770)
    try:
        with pytest.raises(VerificationError, match="another OS principal"):
            receipts.validate_latest(folder, "M1", path, project=root, settings=settings)
        assert state.main(["verify", "M1", "--plan", str(root / "plan.json")]) == 1
    finally:
        evidence.chmod(0o700)
