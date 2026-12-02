"""Slot names, roots, and locks fail closed."""
import json

import pytest
from chef.infrastructure import locking
from chef.slots import commands as slots

from tests.support import isolate


def test_malformed_name_is_rejected(tmp_path, monkeypatch):
    isolate(monkeypatch, tmp_path)
    root = tmp_path / "project"
    adapter = root / ".claude/orchestrator"
    adapter.mkdir(parents=True)
    (adapter / "adapter.json").write_text(json.dumps({
        "schema": 1, "project": "FAKE", "paths": {"stateDir": "_My/missions"},
        "slots": {"enabled": True, "names": ["a"], "client": "fake_{name}", "prepare": []},
    }), encoding="utf-8")
    (adapter / "local.json").write_text(json.dumps({"slots": {"root": str(tmp_path / "slots")}}), encoding="utf-8")
    code, _out, _err = _run(root, "create", "..")
    assert code == slots.USAGE


def _run(root, *args):
    import io
    from contextlib import redirect_stderr, redirect_stdout
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = slots.main(["--project", str(root), *args])
    return code, out.getvalue(), err.getvalue()


def test_outside_root_is_not_inside(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    assert slots.inside_root(root, root / "a")
    assert not slots.inside_root(root, root)
    assert not slots.inside_root(root, tmp_path)


def test_lock_held_is_busy(tmp_path):
    path = tmp_path / "slot.lock"
    with locking.FileLock(str(path), "slot", timeout=0):
        with pytest.raises(locking.LockBusy):
            with locking.FileLock(str(path), "slot", timeout=0):
                pass
