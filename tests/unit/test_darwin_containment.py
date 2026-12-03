"""Darwin libproc ABI and fail-closed process-group observations."""

import ctypes
from types import SimpleNamespace

import pytest

from chef.infrastructure import cli_containment as containment

from tests.support import scenario


def test_darwin_observation_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_darwin_bsd_info_matches_public_abi_layout', [{}]),
        ('test_darwin_identity_uses_microseconds_and_validates_returned_pid', [{}]),
        ('test_darwin_short_read_and_native_load_failure_are_unknown', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('darwin_observation_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_darwin_bsd_info_matches_public_abi_layout':
                        assert ctypes.sizeof(containment._DarwinBSDInfo) == 136
                        assert containment._DarwinBSDInfo.group.offset == 100
                        assert containment._DarwinBSDInfo.start_seconds.offset == 120
                        assert containment._DarwinBSDInfo.start_microseconds.offset == 128
                    if case_id == 'test_darwin_identity_uses_microseconds_and_validates_returned_pid':
                        expected = [23]

                        def information(pid, flavor, argument, pointer, size):
                            assert (pid, flavor, argument, size) == (23, 3, 0, 136)
                            value = ctypes.cast(pointer, ctypes.POINTER(containment._DarwinBSDInfo)).contents
                            value.prefix[3], value.prefix[1], value.group = expected[0], 2, 23
                            value.start_seconds, value.start_microseconds = 1700000000, 123456
                            return size

                        monkeypatch.setattr(containment, '_darwin_library', lambda: SimpleNamespace(proc_pidinfo=information))
                        monkeypatch.setattr(containment, 'sys', SimpleNamespace(platform='darwin'))
                        assert containment.process_start(23) == 'darwin:1700000000:123456'
                        expected[0] = 24
                        assert containment.process_start(23) is None
                    if case_id == 'test_darwin_short_read_and_native_load_failure_are_unknown':
                        monkeypatch.setattr(containment, '_darwin_library', lambda: SimpleNamespace(proc_pidinfo=lambda *args: 1))
                        assert containment._darwin_process_info(23) is None

                        def unavailable():
                            raise OSError('synthetic unavailable libproc')

                        monkeypatch.setattr(containment, '_darwin_library', unavailable)
                        assert containment._darwin_process_info(23) is None
                        assert containment.darwin_group_terminated(23) is False


def test_darwin_observation_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_darwin_group_query_is_scoped_and_live_members_prevent_confirmation', [{'status': status, 'expected': expected} for status, expected in [(5, True), (2, False)]]),
        ('test_darwin_unknown_empty_or_truncated_group_results_never_confirm', [{}]),
        ('test_darwin_permission_failure_never_becomes_an_empty_group', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('darwin_observation_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_darwin_group_query_is_scoped_and_live_members_prevent_confirmation':
                        status = values['status']
                        expected = values['expected']
                        calls = []

                        def members(group, buffer, size):
                            calls.append((group, buffer is None))
                            if buffer is not None:
                                buffer[0] = 23
                            return 1

                        monkeypatch.setattr(containment, '_darwin_library', lambda: SimpleNamespace(proc_listpgrppids=members))
                        monkeypatch.setattr(containment, '_darwin_process_info', lambda pid: {'group': 23, 'status': status})
                        assert containment.darwin_group_terminated(23) is expected
                        assert calls == [(23, True), (23, False)]
                    if case_id == 'test_darwin_unknown_empty_or_truncated_group_results_never_confirm':
                        monkeypatch.setattr(containment, '_darwin_library', lambda: SimpleNamespace(proc_listpgrppids=lambda *args: 0))
                        assert containment.darwin_group_terminated(23) is False

                        def full(group, buffer, size):
                            return 1 if buffer is None else len(buffer)

                        monkeypatch.setattr(containment, '_darwin_library', lambda: SimpleNamespace(proc_listpgrppids=full))
                        assert containment.darwin_group_terminated(23) is False
                        monkeypatch.setattr(containment, '_darwin_library', lambda: SimpleNamespace(proc_listpgrppids=lambda *args: 1000000000))
                        assert containment.darwin_group_terminated(23) is False
                    if case_id == 'test_darwin_permission_failure_never_becomes_an_empty_group':
                        def denied(*args):
                            ctypes.set_errno(13)
                            return 0

                        monkeypatch.setattr(containment, '_darwin_library', lambda: SimpleNamespace(proc_listpgrppids=denied))
                        assert containment.darwin_group_terminated(23) is False
