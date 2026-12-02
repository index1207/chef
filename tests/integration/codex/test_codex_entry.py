"""Codex locates its own adapter directory."""
import json

from chef.slots import commands as slots

from tests.support import isolate


def test_codex_locate_reads_the_codex_adapter(tmp_path, monkeypatch):
    isolate(monkeypatch, tmp_path)
    root = tmp_path / "project"
    adapter = root / ".codex/orchestrator"
    adapter.mkdir(parents=True)
    (adapter / "adapter.json").write_text(json.dumps({
        "schema": 1, "project": "FAKE", "paths": {"stateDir": "_My/missions"},
    }), encoding="utf-8")
    located = slots.locate(str(root), "codex")
    assert located.adapter_path.endswith("adapter.json")
    assert ".codex" in located.adapter_path.replace("\\", "/")
