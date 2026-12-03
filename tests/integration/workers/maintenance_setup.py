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

"""Physical-workspace maintenance boundaries with isolated, invented projects."""

@pytest.fixture(autouse=True)
def preferences(tmp_path, monkeypatch):
    monkeypatch.setattr(service.user_config, "path", lambda: tmp_path / "preferences/config.json")

def _paused_repair(project, workers, config, started, release, result):
    os.environ["CHEF_WORKERS_HOME"] = workers
    service.user_config.path = lambda: Path(config)

    def invoke(spec, selected, runtime, action, context):
        if action == "repair":
            started.set()
            if not release.wait(20):
                raise RuntimeError("repair test was not released")
            Path(project, "generated.txt").write_text("ready", encoding="utf-8")
        return {"schema": 1, "project": project, "status": "repaired" if action == "repair" else "stale",
                "watch": [str(Path(project, "generated.txt"))]}

    service.invoke_provider = invoke
    try:
        value = service.provider({"id": "sample", "command": [os.path.abspath("sample-cli")]},
                                 project, "codex", repair=True, context={})
        result.put(value["status"])
    except BaseException as error:
        result.put(repr(error))
        raise

def _worker_cycle(project, workers, result, config):
    service.user_config.path = lambda: Path(config)
    try:
        store = Store(workers)
        request = {"project": project, "mission": "sample", "unit": "U1", "role": "researcher",
                   "inputDigest": "a" * 64, "ownerRuntime": "codex", "ownerSession": "sample-owner"}
        job = store.reserve(request, [{"runtime": "codex", "available": True,
                                      "roles": ["researcher"], "tools": []}])
        store.start(job["key"], job["token"], os.getpid())
        store.get(job["key"], reconcile=False)
        store.list()
        store.finish(job["key"], job["token"], {"ok": True})
        result.put("completed")
    except BaseException as error:
        result.put(repr(error))
        raise

def _registry_publish(registry, name, ready, go, result):
    try:
        ready.set()
        if not go.wait(10):
            raise RuntimeError("registry test was not released")
        slot_binding.update_registry_entry(registry, {"adapter": name, "roots": ["/fictional/" + name]}, expected=None)
        result.put(name)
    except BaseException as error:
        result.put(repr(error))
        raise

def _request(project):
    return {"project": str(project), "mission": "sample", "unit": "U1", "role": "researcher",
            "inputDigest": "a" * 64, "ownerRuntime": "codex", "ownerSession": "sample-owner"}

def _candidates():
    return [{"runtime": "codex", "available": True, "roles": ["researcher"], "tools": []}]
