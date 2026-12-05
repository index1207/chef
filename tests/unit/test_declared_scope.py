import json
import pytest

from chef.mission import unit_scope


def test_existing_legacy_file_lists_are_exact_and_all_or_nothing(tmp_path):
    (tmp_path / "src").mkdir()
    for name in ("src/first.py", "second.py"):
        (tmp_path / name).touch()
    files = ["src/first.py", "second.py"]
    for cell in ("src/first.py,second.py", "src/first.py, second.py"):
        assert unit_scope.files(tmp_path, cell) == files
        assert unit_scope.declared_scope(tmp_path, cell) == [{"path": path, "kind": "file"} for path in files]
    for cell in ("src/first.py,missing.py", "src/first.py, src/", "src/first.py, ../escape.py",
                 "src/first.py,,second.py", "src/first.py,", "src/first.py,\tsecond.py"):
        assert unit_scope.files(tmp_path, cell) == []
    (tmp_path / "src/first.py,second.py").touch()
    assert unit_scope.files(tmp_path, "src/first.py,second.py") == ["src/first.py,second.py"]
    assert unit_scope.files(tmp_path, json.dumps(files)) == files
















def test_redirected_directory_is_not_a_declared_scope(tmp_path):
    outside = tmp_path / "outside"
    root = tmp_path / "project"
    outside.mkdir()
    root.mkdir()
    try:
        (root / "redirected").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")
    assert unit_scope.declared_scope(root, "redirected/") == []

from tests.support import scenario


def test_declared_scope_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_json_arrays_remain_exact_file_declarations', [{}]),
        ('test_existing_plain_file_and_explicit_legacy_directories', [{}]),
        ('test_clearly_named_legacy_new_file_is_exact_without_changing_file_dispatch', [{'value': value} for value in ['docs/new.txt', 'new.py', 'docs/README']]),
        ('test_legacy_comma_lists_preserve_each_declared_scope', [{'cell': cell, 'expected': expected} for cell, expected in [('src/,docs/', [{'path': 'src', 'kind': 'directory'}, {'path': 'docs', 'kind': 'directory'}]), ('src/feature.py,docs/guide.md', [{'path': 'src/feature.py', 'kind': 'file'}, {'path': 'docs/guide.md', 'kind': 'file'}]), ('src/,docs/guide.md', [{'path': 'src', 'kind': 'directory'}, {'path': 'docs/guide.md', 'kind': 'file'}]), ('first.txt,second.txt', [{'path': 'first.txt', 'kind': 'file'}, {'path': 'second.txt', 'kind': 'file'}])]]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('declared_scope_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_json_arrays_remain_exact_file_declarations':
                        for names in (["docs/first.txt"], ["docs/first.txt", "src/second.py"]):
                            assert unit_scope.declared_scope(tmp_path, json.dumps(names)) == [
                                {"path": value, "kind": "file"} for value in names
                            ]
                            assert unit_scope.files(tmp_path, json.dumps(names)) == names
                    if case_id == 'test_existing_plain_file_and_explicit_legacy_directories':
                        (tmp_path / "readme.txt").write_text("fixture", encoding="utf-8")
                        (tmp_path / "existing").mkdir()
                        assert unit_scope.declared_scope(tmp_path, "readme.txt") == [{"path": "readme.txt", "kind": "file"}]
                        for value in ("existing", "existing/", "planned/"):
                            assert unit_scope.declared_scope(tmp_path, value) == [{"path": value.rstrip("/"), "kind": "directory"}]
                        assert unit_scope.files(tmp_path, "existing/") == []
                    if case_id == 'test_clearly_named_legacy_new_file_is_exact_without_changing_file_dispatch':
                        value = values['value']
                        assert unit_scope.declared_scope(tmp_path, value) == [{"path": value, "kind": "file"}]
                        assert unit_scope.files(tmp_path, value) == []
                    if case_id == 'test_legacy_comma_lists_preserve_each_declared_scope':
                        cell = values['cell']
                        expected = values['expected']
                        assert unit_scope.declared_scope(tmp_path, cell) == expected
                        assert unit_scope.files(tmp_path, cell) == []


def test_declared_scope_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_json_comma_file_name_is_not_split_into_legacy_scopes', [{}]),
        ('test_ambiguous_or_unsafe_declarations_fail_closed', [{'cell': cell} for cell in ['unknown', 'files and documentation', '../outside/', 'assets/*', 'assets//', './assets/', '["assets/"]', '["../outside.txt"]', '["first.txt",42]', '[bad']]),
        ('test_one_unsafe_or_ambiguous_legacy_entry_rejects_the_whole_list', [{'cell': cell} for cell in ['src/,../outside/', 'src/,docs/*', 'src/,unknown', 'src/,files and documentation']]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('declared_scope_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_json_comma_file_name_is_not_split_into_legacy_scopes':
                        cell = '["docs/first,second.txt", "src/feature.py"]'
                        assert unit_scope.declared_scope(tmp_path, cell) == [
                            {"path": "docs/first,second.txt", "kind": "file"},
                            {"path": "src/feature.py", "kind": "file"},
                        ]
                    if case_id == 'test_ambiguous_or_unsafe_declarations_fail_closed':
                        cell = values['cell']
                        assert unit_scope.declared_scope(tmp_path, cell) == []
                    if case_id == 'test_one_unsafe_or_ambiguous_legacy_entry_rejects_the_whole_list':
                        cell = values['cell']
                        assert unit_scope.declared_scope(tmp_path, cell) == []
