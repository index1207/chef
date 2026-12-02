"""A configured registry path that is missing still fails closed."""
from chef.cli import doctor
from chef.infrastructure import user_config

from tests.support import isolate


def test_missing_registry_fails(tmp_path, monkeypatch):
    isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setattr(user_config, "path", lambda: tmp_path / "home/.chef/config.json")
    report = doctor.run("codex")
    assert any(row["level"] == "FAIL" and row["area"] == "registry" for row in report.rows)
