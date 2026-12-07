"""A user message in a transcript becomes distill text. Tool results do not."""
import json

from chef.cli import distill
from tests.support import open_mission, verify_mission


def test_user_text_is_extracted_and_tool_results_are_not(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HAN_DISTILL_LOG", str(tmp_path / "log.tsv"))
    transcript = tmp_path / "session.jsonl"
    transcript.write_text("\n".join([
        json.dumps({"type": "user", "timestamp": "2026-10-19T01:00:00.000Z",
                    "message": {"role": "user", "content": "문자열 메시지"}}),
        json.dumps({"type": "user", "timestamp": "2026-10-19T02:00:00.000Z",
                    "message": {"role": "user", "content": [{"type": "tool_result", "content": "결과만"}]}}),
    ]) + "\n", encoding="utf-8")
    out = tmp_path / "out.md"
    assert distill.main(["extract", "--transcript", str(transcript), "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "문자열 메시지" in text and "결과만" not in text
    capsys.readouterr()


def test_project_check_proof_and_approved_record(tmp_path, monkeypatch, capsys):
    root, folder, _plan = open_mission(tmp_path, monkeypatch)
    log = tmp_path / "distill.tsv"
    monkeypatch.setenv("HAN_DISTILL_LOG", str(log))
    (root / "check.py").write_text(
        "from pathlib import Path\n"
        "if Path('src.py').read_text().strip() != 'value = 1':\n"
        "    raise SystemExit('example input must have value 1')\n"
        "print('example check passed')\n", encoding="utf-8",
    )
    code, normal = verify_mission(root, folder)
    assert code == 0
    (root / "src.py").write_text("value = 2\n", encoding="utf-8")
    code, violation = verify_mission(root, folder)
    assert code == 1
    args = ["--normal", str(normal), "--violation", str(violation), "--check", "check",
            "--fixture", "src.py", "--violation-exit", "1", "--diagnostic", "example input must have value 1"]
    capsys.readouterr()
    assert distill.main(["--runtime", "grok", "check-proof", *args]) == 0
    proof = json.loads(capsys.readouterr().out)
    assert proof["normal"]["exitCode"] == 0 and proof["violation"]["exitCode"] == 1
    assert not log.exists()

    record = ["record", "--session", "sample", "--until", "sample-end", "--verdict", "반영",
              "--dest", "project", "--summary", "Applied the approved example check"]
    assert distill.main(record) == 1
    assert distill.main([*record, *args, "--expect-proof-sha256", "other"]) == 1
    assert not log.exists()
    assert distill.main([*record, *args, "--expect-proof-sha256", proof["proofSha256"]]) == 0
    assert f"[check-proof:{proof['proofSha256']}]" in log.read_text(encoding="utf-8")

    assert distill.main(["check-proof", *args[:-1], "명령 종료 코드 1"]) == 1
    violation_log = violation.with_suffix(".log")
    violation_log.write_text("example input must have value 1\n", encoding="utf-8")
    assert distill.main(["check-proof", *args]) == 1
