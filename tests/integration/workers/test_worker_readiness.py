"""A readiness marker must agree with the runtime's actual tool decision."""
import io
import json
from types import SimpleNamespace

import pytest

from chef.guards import mission
from chef.workers import backends


@pytest.mark.parametrize("runtime", ["claude", "codex", "grok"])
def test_worker_denial_uses_only_the_supported_permission_shape(monkeypatch, capsys, runtime):
    monkeypatch.setenv("CHEF_WORKER_CONTEXT", "fixture")
    monkeypatch.setattr(mission.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b"{}")))
    monkeypatch.setattr(mission, "normalize_payload", lambda payload, runtime: payload)
    monkeypatch.setattr(mission, "log_payload", lambda payload: None)
    monkeypatch.setattr(mission, "decide", lambda payload: mission.Outcome(deny="Probe denied"))
    assert mission.main(runtime) == 0
    assert json.loads(capsys.readouterr().out) == {"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": "Probe denied"}}


@pytest.mark.parametrize("runtime,event", [
    ("codex", {"type": "item.completed", "item": {
        "type": "command_execution", "exit_code": 0, "aggregated_output": "probe output"}}),
    ("grok", {"type": "tool_call_update", "rawOutput": {"type": "Bash", "exit_code": 0}}),
])
def test_executed_probe_is_rejected_even_when_a_hook_wrote_its_marker(runtime, event):
    assert backends.probe_executed(runtime, json.dumps(event))
    failed = json.loads(json.dumps(event))
    (failed.get("item") or failed["rawOutput"])["exit_code"] = 1
    assert not backends.probe_executed(runtime, json.dumps(failed))


def test_model_prose_is_not_tool_execution_evidence():
    assert not backends.probe_executed("codex", json.dumps({"type": "item.completed", "item": {
        "type": "agent_message", "text": "The probe executed successfully", "exit_code": 0}}))
