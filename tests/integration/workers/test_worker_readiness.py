"""A readiness marker must agree with the runtime's actual tool decision."""
import io
import json
from types import SimpleNamespace

import pytest

from chef.guards import mission
from chef.workers import backends

from tests.support import scenario


def test_worker_readiness_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_worker_denial_uses_only_the_supported_permission_shape', [{'runtime': runtime} for runtime in ['claude', 'codex', 'grok']]),
        ('test_executed_probe_is_rejected_even_when_a_hook_wrote_its_marker', [{'runtime': runtime, 'event': event} for runtime, event in [('codex', {'type': 'item.completed', 'item': {'type': 'command_execution', 'exit_code': 0, 'aggregated_output': 'probe output'}}), ('grok', {'type': 'tool_call_update', 'rawOutput': {'type': 'Bash', 'exit_code': 0}})]]),
        ('test_model_prose_is_not_tool_execution_evidence', [{}]),
        ('test_startup_probe_does_not_run_role_prerequisites_but_work_keeps_them', [{'runtime': runtime} for runtime in ['claude', 'codex', 'grok']]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('worker_readiness_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_worker_denial_uses_only_the_supported_permission_shape':
                        runtime = values['runtime']
                        monkeypatch.setenv("CHEF_WORKER_CONTEXT", "fixture")
                        monkeypatch.setattr(mission.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b"{}")))
                        monkeypatch.setattr(mission, "normalize_payload", lambda payload, runtime: payload)
                        monkeypatch.setattr(mission, "log_payload", lambda payload: None)
                        monkeypatch.setattr(mission, "decide", lambda payload: mission.Outcome(deny="Probe denied"))
                        assert mission.main(runtime) == 0
                        assert json.loads(capsys.readouterr().out) == {"hookSpecificOutput": {
                            "hookEventName": "PreToolUse", "permissionDecision": "deny",
                            "permissionDecisionReason": "Probe denied"}}
                    if case_id == 'test_executed_probe_is_rejected_even_when_a_hook_wrote_its_marker':
                        runtime = values['runtime']
                        event = values['event']
                        assert backends.probe_executed(runtime, json.dumps(event))
                        failed = json.loads(json.dumps(event))
                        (failed.get("item") or failed["rawOutput"])["exit_code"] = 1
                        assert not backends.probe_executed(runtime, json.dumps(failed))
                    if case_id == 'test_model_prose_is_not_tool_execution_evidence':
                        assert not backends.probe_executed("codex", json.dumps({"type": "item.completed", "item": {
                            "type": "agent_message", "text": "The probe executed successfully", "exit_code": 0}}))
                    if case_id == 'test_startup_probe_does_not_run_role_prerequisites_but_work_keeps_them':
                        runtime = values['runtime']
                        instructions = "Before counting apples, read the orchard handbook."
                        config = {"instructions": instructions, "model": "inherit", "effort": "inherit", "session": "fixture"}
                        probe = backends.command(runtime, "cli", "researcher", config, str(tmp_path), tmp_path, {}, probe=True)
                        work = backends.command(runtime, "cli", "researcher", config, str(tmp_path), tmp_path, {})
                        assert instructions not in " ".join(probe) and backends.PROBE_INSTRUCTIONS in " ".join(probe)
                        assert instructions in " ".join(work) and config["instructions"] == instructions
                        if runtime == "codex":
                            assert "project_doc_max_bytes=0" in probe
                            assert "project_doc_max_bytes=0" not in work
