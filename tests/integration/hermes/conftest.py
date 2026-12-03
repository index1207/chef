"""Native activity tests must never publish coordination into the user's home."""

import pytest

from chef.infrastructure import user_config


@pytest.fixture(autouse=True)
def isolated_chef_coordination(tmp_path, monkeypatch):
    monkeypatch.setattr(user_config, "path", lambda: tmp_path / "chef-preferences/config.json")
    monkeypatch.setenv("CHEF_WORKERS_HOME", str(tmp_path / "chef-worker-state"))
