"""Global preferences are optional and never silently reset when malformed."""

from pathlib import Path

import pytest

from chef.infrastructure import user_config

from tests.support import scenario


def test_optional_user_config_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_configuration_uses_os_user_home', [{}]),
        ('test_read_supports_utf8_bom_and_preserves_other_preferences', [{'payload': payload} for payload in [b'{"workers":{"mode":"native"},"future":{"enabled":true}}', b'\xef\xbb\xbf{"workers":{"mode":"native"},"future":{"enabled":true}}']]),
        ('test_oversize_configuration_is_rejected', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('optional_user_config_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_configuration_uses_os_user_home':
                        monkeypatch.setattr(Path, "home", lambda: tmp_path)
                        assert user_config.path() == tmp_path / ".chef" / "config.json"
                        assert user_config.read() == {}
                        assert not (tmp_path / ".chef").exists()
                    if case_id == 'test_read_supports_utf8_bom_and_preserves_other_preferences':
                        payload = values['payload']
                        source = tmp_path / "config.json"
                        source.write_bytes(payload)
                        monkeypatch.setattr(user_config, "path", lambda: source)
                        assert user_config.read() == {"workers": {"mode": "native"}, "future": {"enabled": True}}
                        assert source.read_bytes() == payload
                    if case_id == 'test_oversize_configuration_is_rejected':
                        source = tmp_path / "config.json"
                        source.write_bytes(b" " * (user_config.MAX_BYTES + 1))
                        monkeypatch.setattr(user_config, "path", lambda: source)
                        with pytest.raises(ValueError, match="exceeds 1 MiB"):
                            user_config.read()
