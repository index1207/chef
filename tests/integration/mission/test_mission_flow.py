"""A unit cannot be completed from a passing receipt alone."""
from chef.mission import state as mission_state

from tests.support import open_mission, verify_mission


def test_open_mission_records_one_doing_unit(tmp_path, monkeypatch):
    _root, folder, _plan = open_mission(tmp_path, monkeypatch)
    text = (folder / "units.tsv").read_text(encoding="utf-8")
    assert "M1" in text and "doing" in text


def test_complete_without_review_is_rejected(tmp_path, monkeypatch):
    root, folder, _plan = open_mission(tmp_path, monkeypatch)
    code, receipt = verify_mission(root, folder)
    assert code == 0
    assert mission_state.main([
        "complete", "M1", "--receipt", str(receipt), "--done-evidence", "checked",
    ]) != 0
