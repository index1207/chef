import json

import multiprocessing

import os

import signal

import subprocess

import sys

from pathlib import Path

import pytest

from chef.guards import slot_binding

from chef.health import service

from chef.workers import admission

from chef.workers.store import Store

from chef.infrastructure.locking import process_alive

from chef.verification.execution import process_owner_alive

from tests.integration.workers.maintenance_setup import preferences, _paused_repair, _worker_cycle, _registry_publish, _request, _candidates

def test_paused_repair_does_not_hold_other_projects_worker_registry(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    context = multiprocessing.get_context("spawn")
    started, release, results = context.Event(), context.Event(), context.Queue()
    repair = context.Process(target=_paused_repair, args=(str(first), str(tmp_path / "workers"),
                              str(tmp_path / "preferences/config.json"), started, release, results))
    cycle = context.Process(target=_worker_cycle, args=(str(second), str(tmp_path / "workers"), results,
                            str(tmp_path / "preferences/config.json")))
    repair.start()
    try:
        assert started.wait(10)
        cycle.start()
        cycle.join(8)
        assert not cycle.is_alive(), "another project's worker waited for provider repair"
        assert cycle.exitcode == 0
        assert results.get(timeout=3) == "completed"
        assert repair.is_alive(), "repair must still be paused when the other project finishes"
    finally:
        release.set()
        repair.join(10)
        if cycle.pid:
            cycle.join(10)
        for process in (repair, cycle):
            if process.is_alive():
                process.terminate()
                process.join(5)
    assert repair.exitcode == 0
    assert results.get(timeout=3) == "repaired"

def test_same_project_reservation_waits_for_maintenance(tmp_path):
    project = tmp_path / "workspace"
    project.mkdir()
    context = multiprocessing.get_context("spawn")
    started, release, results = context.Event(), context.Event(), context.Queue()
    repair = context.Process(target=_paused_repair, args=(str(project), str(tmp_path / "workers"),
                              str(tmp_path / "preferences/config.json"), started, release, results))
    cycle = context.Process(target=_worker_cycle, args=(str(project), str(tmp_path / "other-workers"), results,
                            str(tmp_path / "preferences/config.json")))
    repair.start()
    try:
        assert started.wait(10)
        cycle.start()
        # A short bounded join checks exclusion; release is event-driven.
        cycle.join(0.3)
        assert cycle.is_alive()
        release.set()
        repair.join(10)
        cycle.join(10)
        assert repair.exitcode == cycle.exitcode == 0
        assert {results.get(timeout=3), results.get(timeout=3)} == {"repaired", "completed"}
    finally:
        release.set()
        for process in (repair, cycle):
            if process.pid:
                process.join(5)
                if process.is_alive():
                    process.terminate()
                    process.join(5)

def test_admission_context_cannot_cross_project_or_outlive_lease(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    root = tmp_path / "workers"
    with admission.lease(first, root) as held:
        with admission.lease(first, root, supplied=held):
            pass
        with pytest.raises(ValueError, match="matching lease"):
            with admission.lease(second, root, supplied=held):
                pass
    with pytest.raises(ValueError, match="matching lease"):
        with admission.lease(first, root, supplied=held):
            pass
    with pytest.raises(ValueError, match="Chef lease"):
        with admission.lease(first, root, supplied={"active": True}):
            pass

def test_supplied_maintenance_requires_the_actual_canonical_lock(tmp_path, monkeypatch):
    project = tmp_path / "workspace"
    project.mkdir()
    monkeypatch.setattr(service.user_config, "path", lambda: tmp_path / "preferences/config.json")
    with service.maintenance_lock(project, "codex") as held:
        with service.maintenance_lock(project, "codex", held):
            pass
        with pytest.raises(service.managed.Conflict, match="canonical"):
            with service.maintenance_lock(project, "codex", {**held, "slotLockPath": str(tmp_path / "other.lock")}):
                pass
    with pytest.raises(service.managed.Conflict, match="canonical"):
        with service.maintenance_lock(project, "codex", held):
            pass

def test_concurrent_registry_entries_and_recovery_intent_preserve_neighbors(tmp_path):
    registry = tmp_path / "registry"
    context = multiprocessing.get_context("spawn")
    ready = [context.Event(), context.Event()]
    go, results = context.Event(), context.Queue()
    processes = [context.Process(target=_registry_publish, args=(str(registry), name, ready[index], go, results))
                 for index, name in enumerate(("first", "second"))]
    for process in processes:
        process.start()
    try:
        assert all(event.wait(10) for event in ready)
        go.set()
        for process in processes:
            process.join(10)
            assert process.exitcode == 0
    finally:
        go.set()
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(5)
    assert {results.get(timeout=3), results.get(timeout=3)} == {"first", "second"}
    before = slot_binding.read_registry_entry(registry, "first")
    after = {**before, "identities": [{"kind": "projectId", "value": "fictional-first"}]}
    assert slot_binding.update_registry_entry(registry, after, expected=before)["changed"]
    neighbor = slot_binding.read_registry_entry(registry, "second")
    changed_neighbor = {**neighbor, "identities": [{"kind": "projectId", "value": "fictional-second"}]}
    slot_binding.update_registry_entry(registry, changed_neighbor, expected=neighbor)
    # Simulate retry after the first entry was published but its caller exited.
    assert not slot_binding.update_registry_entry(registry, after, expected=before)["changed"]
    assert slot_binding.read_registry_entry(registry, "second") == changed_neighbor
    with pytest.raises(ValueError, match="changed during publication"):
        slot_binding.update_registry_entry(registry, {**after, "roots": ["/new"]}, expected=before)
    assert {entry["adapter"] for entry in json.loads((registry / "projects.json").read_text())} == {"first", "second"}

def test_registry_inspection_does_not_create_or_lock_missing_registry(tmp_path):
    registry = tmp_path / "absent-registry"
    assert slot_binding.read_registry_entry(registry, "sample") is None
    assert not registry.exists()

def test_other_worker_home_cannot_hide_a_reservation_from_repair(tmp_path, monkeypatch):
    project = tmp_path / "workspace"
    project.mkdir()
    first, second = tmp_path / "first-store", tmp_path / "second-store"
    monkeypatch.setenv("CHEF_WORKERS_HOME", str(second))
    config = project / ".codex/orchestrator"
    config.mkdir(parents=True)
    (config / "adapter.json").write_text(json.dumps({"schema": 1, "paths": {"stateDir": "state"}}))
    state = project / "state"
    state.mkdir()
    (state / "ACTIVE").write_text(json.dumps({"id": "sample", "session": "sample-owner", "runtime": "codex"}))
    store = Store(first)
    job = store.reserve(_request(project), _candidates())
    assert admission.project_path(project, first) == admission.project_path(project, second)
    assert set(admission.known_stores(project, second)) == {first, second}
    calls = []

    def invoke(spec, selected, runtime, action, context):
        calls.append(action)
        return {"status": "stale" if action == "inspect" else "repaired", "cacheable": False}

    monkeypatch.setattr(service, "invoke_provider", invoke)
    result = service.provider({"id": "sample", "command": [os.path.abspath("sample-cli")]},
                              project, "codex", repair=True, context={})
    assert result["status"] == "busy" and calls == ["inspect"]
    store.finish(job["key"], job["token"], {"ok": True})
    result = service.provider({"id": "sample", "command": [os.path.abspath("sample-cli")]},
                              project, "codex", repair=True, context={})
    assert result["status"] == "repaired" and calls[-2:] == ["inspect", "repair"]

@pytest.mark.parametrize("damage", ["removed", "corrupt", "empty", "unreadable"])
def test_bound_store_damage_does_not_become_idle(tmp_path, monkeypatch, damage):
    project = tmp_path / "workspace"
    project.mkdir()
    store = Store(tmp_path / "bound-store")
    store.reserve(_request(project), _candidates())
    if damage == "removed":
        store.path.unlink()
        with pytest.raises(ValueError, match="bound worker registry is missing"):
            store.reserve(_request(project), _candidates())
        assert not store.path.exists()
    elif damage == "corrupt":
        store.path.write_text("not json", encoding="utf-8")
    elif damage == "empty":
        store.path.write_text("", encoding="utf-8")
    else:
        original = service.managed.snapshot

        def denied(path):
            if Path(path) == store.path:
                raise PermissionError("invented denied worker index")
            return original(path)

        monkeypatch.setattr(service.managed, "snapshot", denied)
    with pytest.raises((ValueError, OSError)):
        service.busy(project, tmp_path / "unrelated-default-store")

def test_registration_and_first_publication_crashes_are_retryable_without_erasing_old_indices(tmp_path, monkeypatch):
    project = tmp_path / "workspace"
    project.mkdir()
    store = Store(tmp_path / "bound-store")
    with admission.lease(project, store.root):
        pass
    assert not service.busy(project, tmp_path / "other-store")

    original = store._write
    writes = []

    def fail_write(state):
        writes.append(len(state["jobs"]))
        if len(writes) == 2:
            raise OSError("invented interruption before job publication")
        return original(state)

    monkeypatch.setattr(store, "_write", fail_write)
    with pytest.raises(OSError, match="interruption"):
        store.reserve(_request(project), _candidates())
    assert writes == [0, 1]
    assert store.path.exists()
    assert not service.busy(project, tmp_path / "other-store")
    monkeypatch.setattr(store, "_write", original)
    assert store.reserve(_request(project), _candidates())["created"]

@pytest.mark.parametrize("behavior", ["timeout", "returned", "invalid", "failed"])
def test_provider_descendants_are_gone_before_repair_admission_is_released(tmp_path, monkeypatch, behavior):
    project = tmp_path / "workspace"
    project.mkdir()
    monkeypatch.setenv("CHEF_WORKERS_HOME", str(tmp_path / "provider-store"))
    monkeypatch.setenv("PYTHONPATH", str(Path(service.__file__).parents[2]))
    child = project / "child.py"
    child.write_text("""import json, os, subprocess, sys, time
from pathlib import Path
from chef.verification.execution import process_start
if sys.argv[1] == 'child':
    subprocess.Popen([sys.executable, __file__, 'grandchild'], stdin=subprocess.DEVNULL)
Path(sys.argv[1] + '.json').write_text(json.dumps({'pid': os.getpid(), 'processStart': process_start(os.getpid())}))
time.sleep(30)
Path('late-write.txt').write_text('escaped process wrote after repair')
""", encoding="utf-8")
    provider = project / "provider.py"
    provider.write_text("""import json, subprocess, sys, time
from pathlib import Path
request = json.load(sys.stdin)
if request['action'] == 'repair':
    subprocess.Popen([sys.executable, 'child.py', 'child'], stdin=subprocess.DEVNULL)
    deadline = time.monotonic() + 2
    while not (Path('child.json').exists() and Path('grandchild.json').exists()):
        if time.monotonic() >= deadline:
            raise RuntimeError('test descendants did not start')
        time.sleep(.01)
    if sys.argv[1] == 'timeout':
        time.sleep(30)
    if sys.argv[1] == 'invalid':
        print('invalid provider JSON', flush=True)
        sys.exit(0)
    if sys.argv[1] == 'failed':
        sys.exit(7)
print(json.dumps({'schema': 1, 'project': request['project'],
                  'status': 'stale' if request['action'] == 'inspect' else 'repaired', 'cacheable': False}), flush=True)
""", encoding="utf-8")
    spec = {"id": "contained", "command": [sys.executable, str(provider), behavior], "timeoutSeconds": 3}
    try:
        if behavior == "timeout":
            with pytest.raises(subprocess.TimeoutExpired):
                service.provider(spec, project, "codex", repair=True, context={})
        elif behavior in ("invalid", "failed"):
            with pytest.raises(ValueError):
                service.provider(spec, project, "codex", repair=True, context={})
        else:
            assert service.provider(spec, project, "codex", repair=True, context={})["status"] == "repaired"
        # A different worker home enters the same workspace boundary only
        # after the provider returned; all owned descendants must already be gone.
        with admission.lease(project, tmp_path / "next-store"):
            for name in ("child", "grandchild"):
                owner = json.loads((project / (name + ".json")).read_text())
                assert not process_owner_alive(owner)
                assert not process_alive(owner["pid"])
            assert not (project / "late-write.txt").exists()
    finally:
        # Cleanup is limited to the exact process lifetime recorded by the test.
        for name in ("child", "grandchild"):
            path = project / (name + ".json")
            if path.exists():
                owner = json.loads(path.read_text())
                if process_owner_alive(owner):
                    os.kill(owner["pid"], signal.SIGTERM)

@pytest.mark.parametrize("record_failure", [False, True])
def test_uncertain_provider_cleanup_fences_later_health_and_reservation(tmp_path, monkeypatch, record_failure):
    project = tmp_path / "workspace"
    other = tmp_path / "independent-workspace"
    project.mkdir()
    other.mkdir()
    workers = tmp_path / "workers"
    spec = {"id": "sample", "command": [os.path.abspath("sample-cli")]}
    calls = []
    details = {"reason": "process-cleanup-unconfirmed", "platform": "nt", "pid": 12345,
               "ownedPids": [12345], "complete": False}

    def invoke(spec, selected, runtime, action, context):
        calls.append(action)
        if action == "repair":
            raise service.cli_process.CleanupUncertain("invented incomplete cleanup proof", details)
        return {"status": "stale"}

    original = admission.atomic_write_json

    def write(path, value, **options):
        if record_failure and value.get("phase") == "cleanup-unconfirmed":
            raise OSError("invented failure to update cleanup evidence")
        return original(path, value, **options)

    monkeypatch.setattr(admission, "atomic_write_json", write)
    monkeypatch.setattr(service, "invoke_provider", invoke)
    with pytest.raises(service.cli_process.CleanupUncertain):
        service.provider(spec, project, "codex", repair=True, context={}, workers_root=workers)
    marker = admission.project_path(project).with_name("provider-operation.json")
    assert marker.exists()
    assert json.loads(marker.read_text())["phase"] == ("prepared" if record_failure else "cleanup-unconfirmed")
    monkeypatch.setattr(service, "invoke_provider", lambda *args: pytest.fail("uncertain operation was skipped"))
    with pytest.raises(ValueError, match="cleanup is unconfirmed"):
        service.provider(spec, project, "codex", repair=True, context={}, workers_root=workers)
    with pytest.raises(ValueError, match="cleanup is unconfirmed"):
        service.provider(spec, project, "codex", repair=False, context={})
    with pytest.raises(ValueError, match="cleanup is unconfirmed"):
        Store(tmp_path / "other-worker-home").reserve(_request(project), _candidates())
    assert Store(workers).reserve(_request(other), _candidates())["created"]
    assert calls == ["inspect", "repair"]
    if not record_failure:
        # Recovery uses the common engine's termination proof, never a new
        # provider response that happens to say healthy.
        monkeypatch.setattr(service.cli_process, "cleanup_confirmed", lambda value: value == details)
        monkeypatch.setattr(service, "invoke_provider", lambda *args: {"status": "healthy", "cacheable": False})
        assert service.provider(spec, project, "codex", repair=True, context={}, workers_root=workers)["status"] == "healthy"
        assert not marker.exists()
