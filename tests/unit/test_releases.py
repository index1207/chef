"""Immutable content snapshots and fail-closed publication in temporary trees."""

from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path

import pytest

from chef.infrastructure import releases


def make_source(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "entry.py").write_text("print('ready')\n", encoding="utf-8")
    (root / "package").mkdir()
    (root / "package/설명.txt").write_text("정확한 UTF-8 자료\n", encoding="utf-8")
    return root


@pytest.fixture
def source(tmp_path):
    return make_source(tmp_path)






















def test_concurrent_publish_reuses_one_complete_release(source, tmp_path):
    plan = releases.plan_tree(source, tmp_path / "releases")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(releases.publish, [plan, plan]))
    assert sum(result["created"] for result in results) == 1
    assert releases.verify(results[0]["root"])["manifest"] == plan["manifest"]


def test_linked_inputs_are_rejected(source, tmp_path):
    linked = source / "linked.txt"
    try:
        linked.symlink_to(source / "entry.py")
    except OSError:
        pytest.skip("Creating symbolic links is unavailable")
    with pytest.raises(releases.ReleaseError, match="Linked"):
        releases.plan_tree(source, tmp_path / "releases")

from tests.support import scenario


def test_immutable_release_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_planning_is_read_only_and_publication_is_content_addressed', [{}]),
        ('test_changed_source_and_added_source_file_require_a_new_plan', [{}]),
        ('test_explicit_files_do_not_copy_unselected_state', [{}]),
        ('test_source_change_during_copy_never_publishes', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('immutable_release_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    source = make_source(tmp_path)
                    if case_id == 'test_planning_is_read_only_and_publication_is_content_addressed':
                        parent = tmp_path / "releases"
                        plan = releases.plan_tree(source, parent)
                        assert not parent.exists()
                        result = releases.publish(plan)
                        release = Path(result["root"])
                        assert result["created"] is True
                        assert release.name == plan["releaseId"]
                        assert (release / "package/설명.txt").read_text(encoding="utf-8") == "정확한 UTF-8 자료\n"
                        assert releases.verify(release)["manifest"] == plan["manifest"]
                        assert releases.publish(plan)["created"] is False
                        (source / "entry.py").write_text("print('new')\n", encoding="utf-8")
                        assert (release / "entry.py").read_text(encoding="utf-8") == "print('ready')\n"
                        assert releases.verify(release)
                    if case_id == 'test_changed_source_and_added_source_file_require_a_new_plan':
                        plan = releases.plan_tree(source, tmp_path / "releases")
                        (source / "new.txt").write_text("new", encoding="utf-8")
                        with pytest.raises(releases.ReleaseError, match="source changed"):
                            releases.publish(plan)
                        assert not (tmp_path / "releases").exists()
                    if case_id == 'test_explicit_files_do_not_copy_unselected_state':
                        plan = releases.plan_tree(source, tmp_path / "releases", files=["entry.py"])
                        (source / "local.json").write_text("{}", encoding="utf-8")
                        result = releases.publish(plan)
                        assert sorted(path.name for path in Path(result["root"]).iterdir()) == [releases.MANIFEST, "entry.py"]
                    if case_id == 'test_source_change_during_copy_never_publishes':
                        parent = tmp_path / "releases"
                        plan = releases.plan_tree(source, parent)
                        original = releases.shutil.copyfileobj

                        def mutate(reader, writer):
                            original(reader, writer)
                            (source / "new.txt").write_text("concurrent", encoding="utf-8")

                        monkeypatch.setattr(releases.shutil, "copyfileobj", mutate)
                        with pytest.raises(releases.ReleaseError, match="while copying"):
                            releases.publish(plan)
                        assert list(parent.iterdir()) == []


def test_immutable_release_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_unknown_destination_is_not_overwritten', [{}]),
        ('test_unknown_destination_created_during_publication_is_preserved', [{}]),
        ('test_verification_rejects_unknown_or_modified_outputs', [{'change': change} for change in ['content', 'unknown-file', 'unknown-directory', 'missing']]),
        ('test_release_paths_cannot_escape_source', [{'name': name} for name in ['../escape', '/absolute', 'folder/../escape', 'folder\\escape', '.', 'C:escape']]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('immutable_release_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    source = make_source(tmp_path)
                    if case_id == 'test_unknown_destination_is_not_overwritten':
                        parent = tmp_path / "releases"
                        plan = releases.plan_tree(source, parent)
                        destination = parent / plan["releaseId"]
                        destination.mkdir(parents=True)
                        (destination / "unknown.txt").write_text("keep", encoding="utf-8")
                        with pytest.raises((releases.ReleaseError, OSError)):
                            releases.publish(plan)
                        assert (destination / "unknown.txt").read_text(encoding="utf-8") == "keep"
                        assert not (destination / "entry.py").exists()
                    if case_id == 'test_unknown_destination_created_during_publication_is_preserved':
                        plan = releases.plan_tree(source, tmp_path / "releases")
                        original = releases._rename_new

                        def race(staging, destination):
                            destination.mkdir()
                            original(staging, destination)

                        monkeypatch.setattr(releases, "_rename_new", race)
                        with pytest.raises((releases.ReleaseError, OSError)):
                            releases.publish(plan)
                        destination = Path(plan["releasesDirectory"]) / plan["releaseId"]
                        assert destination.is_dir() and list(destination.iterdir()) == []
                    if case_id == 'test_verification_rejects_unknown_or_modified_outputs':
                        change = values['change']
                        result = releases.publish(releases.plan_tree(source, tmp_path / "releases"))
                        root = Path(result["root"])
                        if change == "content":
                            (root / "entry.py").write_text("different", encoding="utf-8")
                        elif change == "unknown-file":
                            (root / "extra.txt").write_text("extra", encoding="utf-8")
                        elif change == "unknown-directory":
                            (root / "extra").mkdir()
                        else:
                            (root / "entry.py").unlink()
                        with pytest.raises((releases.ReleaseError, OSError)):
                            releases.verify(root)
                    if case_id == 'test_release_paths_cannot_escape_source':
                        name = values['name']
                        with pytest.raises(releases.ReleaseError, match="relative"):
                            releases.plan_tree(source, tmp_path / "releases", files=[name])


def test_immutable_release_3(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_case_collisions_and_forged_plans_are_rejected', [{}]),
        ('test_copy_failure_only_removes_its_own_staging_directory', [{}]),
        ('test_manifest_itself_cannot_be_an_input', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('immutable_release_3', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    source = make_source(tmp_path)
                    if case_id == 'test_case_collisions_and_forged_plans_are_rejected':
                        with pytest.raises(releases.ReleaseError, match="collide"):
                            releases.plan_tree(source, tmp_path / "releases", files=["entry.py", "ENTRY.py"])
                        plan = releases.plan_tree(source, tmp_path / "releases")
                        forged = copy.deepcopy(plan)
                        forged["manifest"]["files"]["entry.py"]["sha256"] = "0" * 64
                        with pytest.raises(releases.ReleaseError, match="identity"):
                            releases.publish(forged)
                    if case_id == 'test_copy_failure_only_removes_its_own_staging_directory':
                        parent = tmp_path / "releases"
                        parent.mkdir()
                        unrelated = parent / ".release-another-operation"
                        unrelated.mkdir()
                        (unrelated / "keep.txt").write_text("keep", encoding="utf-8")
                        plan = releases.plan_tree(source, parent)

                        def fail(*_):
                            raise OSError("copy stopped")

                        monkeypatch.setattr(releases.shutil, "copyfileobj", fail)
                        with pytest.raises(OSError, match="copy stopped"):
                            releases.publish(plan)
                        assert list(parent.iterdir()) == [unrelated]
                    if case_id == 'test_manifest_itself_cannot_be_an_input':
                        (source / releases.MANIFEST).write_text(json.dumps({"schema": 1}), encoding="utf-8")
                        with pytest.raises(releases.ReleaseError, match="reserved"):
                            releases.plan_tree(source, tmp_path / "releases")
