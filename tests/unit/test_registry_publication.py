"""Atomic workspace claims using invented registries and independent writers."""

import json
import multiprocessing
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from chef.guards import slot_binding


def _planned_claim(registry, root, planned, commit, result):
    expected = slot_binding.read_registry_entry(registry, "first")
    entry = {"adapter": "first", "roots": [root]}
    planned.set()
    if not commit.wait(10):
        raise RuntimeError("claim test did not release its plan")
    try:
        slot_binding.update_registry_entry(registry, entry, expected=expected)
    except ValueError as error:
        result.put({"status": "rejected", "reason": str(error)})
    else:
        result.put({"status": "committed"})


def _mixed_writer(registry, root, kind, ready, go, result):
    os.environ["HAN_ADAPTERS_DIR"] = registry
    ready.set()
    if not go.wait(10):
        raise RuntimeError("mixed writer test did not release")
    if kind == "public":
        config = SimpleNamespace(runtime="codex", main=str(Path(root).parent), project_name="fictional-group",
                                 vcs=SimpleNamespace(has_workspaces=False), slot_path=lambda name: root)
        slot_binding.record_slot_registry(config, "first")
    else:
        before = slot_binding.read_registry_entry(registry, "second")
        entry = {**before, "identities": slot_binding.project_identities(root, project_id="fictional-group")}
        slot_binding.update_registry_entry(registry, entry, expected=before)
    result.put(kind)


def test_commit_rechecks_other_adapters_claimed_after_planning(tmp_path):
    registry, root = tmp_path / "registry", tmp_path / "workspace"
    root.mkdir()
    context = multiprocessing.get_context("spawn")
    planned, commit, result = context.Event(), context.Event(), context.Queue()
    process = context.Process(target=_planned_claim, args=(str(registry), str(root), planned, commit, result))
    process.start()
    try:
        assert planned.wait(10)
        other = {"adapter": "second", "roots": [str(root)]}
        neighbor = {"adapter": "neighbor", "roots": [str(tmp_path / "unrelated")]}
        slot_binding.update_registry_entry(registry, other, expected=None)
        slot_binding.update_registry_entry(registry, neighbor, expected=None)
        before = (registry / "projects.json").read_bytes()
        commit.set()
        process.join(10)
        assert process.exitcode == 0
        outcome = result.get(timeout=3)
        assert outcome["status"] == "rejected" and "exclusive root" in outcome["reason"]
        assert (registry / "projects.json").read_bytes() == before
    finally:
        commit.set()
        if process.is_alive():
            process.terminate()
            process.join(5)








def test_public_and_extension_writers_preserve_independent_entries(tmp_path):
    registry = tmp_path / "registry"
    roots = [tmp_path / "first", tmp_path / "second"]
    for name, root in zip(("first", "second"), roots):
        root.mkdir()
        slot_binding.update_registry_entry(registry, {"adapter": name, "roots": [str(root)]}, expected=None)
    context = multiprocessing.get_context("spawn")
    ready, go, results = [context.Event(), context.Event()], context.Event(), context.Queue()
    processes = [context.Process(target=_mixed_writer, args=(str(registry), str(root), kind, ready[index], go, results))
                 for index, (root, kind) in enumerate(zip(roots, ("public", "extension")))]
    for process in processes:
        process.start()
    try:
        assert all(event.wait(10) for event in ready)
        go.set()
        for process in processes:
            process.join(10)
            assert process.exitcode == 0
        assert {results.get(timeout=3), results.get(timeout=3)} == {"public", "extension"}
        for name in ("first", "second"):
            entry = slot_binding.read_registry_entry(registry, name)
            assert {"kind": "projectId", "value": "fictional-group"} in entry["identities"]
        assert slot_binding.read_slot_binding(roots[0])["adapter"] == "first"
    finally:
        go.set()
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(5)

from tests.support import scenario


def test_exclusive_registry_claims_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_exclusive_claims_conflict_across_adapter_names', [{'claim': claim} for claim in ['root', 'path', 'canonicalPath', 'p4ClientRoot', 'p4Client']]),
        ('test_shared_project_ids_and_broad_fallback_roots_are_not_exclusive', [{}]),
        ('test_idempotent_retry_also_rechecks_current_exclusive_claims', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('exclusive_registry_claims_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_exclusive_claims_conflict_across_adapter_names':
                        claim = values['claim']
                        registry, root = tmp_path / "registry", tmp_path / "workspace"
                        root.mkdir()
                        first = {"adapter": "first", "roots": []}
                        second = {"adapter": "second", "roots": [str(tmp_path / "other")]}
                        if claim == "root":
                            first["roots"] = [str(root)]
                            second["roots"] = [str(root / ".")]
                        elif claim == "p4Client":
                            first["identities"] = second["identities"] = [{"kind": claim, "value": "fictional-client"}]
                        else:
                            first["roots"] = [str(root)]
                            second["identities"] = [{"kind": claim, "value": str(root)}]
                        slot_binding.update_registry_entry(registry, first, expected=None)
                        with pytest.raises(ValueError, match="exclusive"):
                            slot_binding.update_registry_entry(registry, second, expected=None)
                        assert slot_binding.read_registry_entry(registry, "second") is None
                    if case_id == 'test_shared_project_ids_and_broad_fallback_roots_are_not_exclusive':
                        registry = tmp_path / "registry"
                        for name, root in (("fallback", str(tmp_path / "*")), ("first", str(tmp_path / "first")),
                                           ("second", str(tmp_path / "second"))):
                            entry = {"adapter": name, "roots": [root],
                                     "identities": [{"kind": "projectId", "value": "fictional-group"}]}
                            slot_binding.update_registry_entry(registry, entry, expected=None)
                        assert len(json.loads((registry / "projects.json").read_text())) == 3
                    if case_id == 'test_idempotent_retry_also_rechecks_current_exclusive_claims':
                        registry = tmp_path / "registry"
                        first = {"adapter": "first", "roots": [str(tmp_path / "workspace")]}
                        slot_binding.update_registry_entry(registry, first, expected=None)
                        # Simulate a legacy writer outside the new publication protocol.
                        second = {**first, "adapter": "second"}
                        (registry / "projects.json").write_text(json.dumps([first, second]))
                        before = (registry / "projects.json").read_bytes()
                        with pytest.raises(ValueError, match="exclusive root"):
                            slot_binding.update_registry_entry(registry, first, expected=None)
                        assert (registry / "projects.json").read_bytes() == before
