"""Every listed guard command is judged. The list lives in the fixture file."""
import json

from tests.support import SAMPLE_ADAPTER, command_reason, each_guard_command, load_guard_commands


def test_guard_corpus_runs_every_listed_command():
    adapter = json.loads(SAMPLE_ADAPTER.read_text(encoding="utf-8"))
    missed = []
    seen = 0
    for name, tool, expect_deny, command in each_guard_command():
        seen += 1
        denied = command_reason(adapter, command, tool) != ""
        if denied != expect_deny:
            missed.append(f"{name}: {command!r}")
    expected = sum(len(commands) for commands in load_guard_commands().values())
    assert seen == expected
    assert missed == []
