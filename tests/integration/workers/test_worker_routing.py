"""Service boundaries reject conflicts before a worker starts."""
import json

import pytest
from chef.workers import policy


@pytest.fixture
def preferences(tmp_path, monkeypatch):
    path = tmp_path / "preferences.json"
    monkeypatch.setattr(policy.user_config, "path", lambda: path)

    def write(workers):
        path.write_text(json.dumps({"workers": workers}), encoding="utf-8")

    return write


def test_default_policy_keeps_every_service_available(preferences):
    result = policy.resolve({}, {}, owner_runtime="codex", role="dev-medium")
    assert result["allowedRuntimes"] == list(policy.RUNTIMES)


def test_role_pin_limits_only_that_role(preferences):
    preferences({"roleRouting": {"dev-medium": {"runtime": "claude"}}})
    assert policy.resolve({}, {}, owner_runtime="codex", role="dev-medium")["allowedRuntimes"] == ["claude"]
    assert policy.resolve({}, {}, owner_runtime="codex", role="researcher")["allowedRuntimes"] == list(policy.RUNTIMES)


def test_mode_conflicts_with_the_allowed_services(preferences):
    preferences({"runtimes": ["claude"]})
    with pytest.raises(ValueError, match="mode conflicts"):
        policy.resolve({"mode": "codex"}, {}, owner_runtime="codex", role="dev-medium")
