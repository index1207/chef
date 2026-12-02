"""Grok doctor uses the same missing-registry failure as the other runtimes."""
from chef.cli import doctor

from tests.support import isolate


def test_grok_missing_registry_fails(tmp_path, monkeypatch):
    isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    report = doctor.run("grok")
    assert any(row["level"] == "FAIL" and row["area"] == "registry" for row in report.rows)
