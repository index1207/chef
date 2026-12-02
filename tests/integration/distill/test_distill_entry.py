"""A user message in a transcript becomes distill text. Tool results do not."""
import json

from chef.cli import distill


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
