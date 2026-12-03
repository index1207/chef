"""Installer-specific version declarations must describe one release."""

import json

import pytest

from tools.check_architecture import inspect_versions


def make_release(tmp_path):
    manifests = {
        ".claude-plugin/marketplace.json": {"plugins": [{"name": "chef", "version": "1.2.3"}]},
        **{"plugins/chef/." + runtime + "-plugin/plugin.json": {"version": "1.2.3"}
           for runtime in ("claude", "codex", "grok")},
    }
    for name, data in manifests.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
    hermes = tmp_path / "plugins/chef/hermes/plugin.yaml"
    hermes.parent.mkdir()
    hermes.write_text("name: chef\nversion: 1.2.3\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def release(tmp_path):
    return make_release(tmp_path)

from tests.support import scenario


def test_installer_version_contract_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_all_native_release_versions_match', [{}]),
        ('test_each_stale_installer_manifest_is_rejected', [{'manifest': manifest} for manifest in ['.claude-plugin/marketplace.json', 'plugins/chef/.claude-plugin/plugin.json', 'plugins/chef/.codex-plugin/plugin.json', 'plugins/chef/.grok-plugin/plugin.json', 'plugins/chef/hermes/plugin.yaml']]),
        ('test_missing_native_version_is_rejected', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('installer_version_contract_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    release = make_release(tmp_path)
                    if case_id == 'test_all_native_release_versions_match':
                        assert inspect_versions(release) == []
                    if case_id == 'test_each_stale_installer_manifest_is_rejected':
                        manifest = values['manifest']
                        path = release / manifest
                        path.write_text(path.read_text(encoding="utf-8").replace("1.2.3", "1.2.2"), encoding="utf-8")
                        assert "release versions differ" in inspect_versions(release)[0]
                    if case_id == 'test_missing_native_version_is_rejected':
                        (release / "plugins/chef/hermes/plugin.yaml").write_text("name: chef\n", encoding="utf-8")
                        assert inspect_versions(release) == ["release versions must be nonempty strings"]
