"""Native discovery uses bounded processes and plugin-scoped metadata."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from chef.infrastructure import cli_process, native_inventory as native
from chef.workers import process as worker_process




























def _alive(pid):
    if os.name == "nt":
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            status = ctypes.c_ulong()
            assert kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(status))
            return status.value == 259
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A killed descendant can remain a zombie until its external reaper runs.
    stat = Path("/proc") / str(pid) / "stat"
    return not stat.exists() or stat.read_text().split()[2] != "Z"


@pytest.mark.parametrize("parent_exits", [False, True])
def test_deadline_or_early_exit_cleans_owned_descendant_holding_pipes(tmp_path, parent_exits):
    marker = tmp_path / "child.pid"
    child = "import time; time.sleep(30)"
    program = ("import pathlib,subprocess,sys,time; "
               "p=subprocess.Popen([sys.executable,'-c',sys.argv[2]]); "
               "pathlib.Path(sys.argv[1]).write_text(str(p.pid)); "
               + ("sys.exit(0)" if parent_exits else "time.sleep(30)"))
    before = time.monotonic()
    argv = [sys.executable, "-c", program, str(marker), child]
    if parent_exits:
        assert native.run(argv, cwd=tmp_path, timeout=3).returncode == 0
    else:
        with pytest.raises(subprocess.TimeoutExpired):
            native.run(argv, cwd=tmp_path, timeout=1)
    assert time.monotonic() - before < 8
    assert marker.is_file()
    assert not _alive(int(marker.read_text()))


def test_timeout_never_terminates_an_independent_process(tmp_path):
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            native.run([sys.executable, "-c", "import time; time.sleep(30)"], cwd=tmp_path, timeout=0.1)
        assert other.poll() is None
    finally:
        other.kill()
        other.wait(timeout=5)

from tests.support import scenario


def test_native_inventory_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_worker_compatibility_path_is_the_shared_process_engine', [{}]),
        ('test_native_inventory_uses_runtime_specific_literal_argv', [{}]),
        ('test_inventory_errors_are_not_usable_records', [{'runtime': runtime} for runtime in ['claude', 'codex', 'grok']]),
        ('test_temporary_inventory_failures_have_typed_retry_metadata', [{'error': error, 'reason': reason} for error, reason in [(subprocess.TimeoutExpired('fixture', 1), 'native-inventory-timeout'), (OSError('fixture'), 'native-inventory-process-failed'), (RuntimeError('fixture'), 'native-inventory-process-failed')]]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('native_inventory_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_worker_compatibility_path_is_the_shared_process_engine':
                        assert worker_process is cli_process
                    if case_id == 'test_native_inventory_uses_runtime_specific_literal_argv':
                        calls = []
                        monkeypatch.setattr(native.shutil, "which", lambda name, **_: "/bin/" + name)

                        def run(argv, **kwargs):
                            calls.append((argv, kwargs))
                            return subprocess.CompletedProcess(argv, 0, '{"plugins": []}', "")

                        monkeypatch.setattr(native, "run", run)
                        assert native.native_json("codex", tmp_path, timeout=7) == {"plugins": []}
                        assert native.native_json("grok", tmp_path) == {"plugins": []}
                        assert calls[0][0] == ["/bin/codex", "plugin", "list", "--json"]
                        assert calls[0][1]["timeout"] == 7
                        assert calls[1][0] == ["/bin/grok", "inspect", "--json"]
                    if case_id == 'test_inventory_errors_are_not_usable_records':
                        runtime = values['runtime']
                        monkeypatch.setattr(native.shutil, "which", lambda *args, **kwargs: sys.executable)
                        monkeypatch.setattr(native, "run", lambda argv, **kwargs: subprocess.CompletedProcess(argv, 3, "", "failed"))
                        with pytest.raises(ValueError, match="Cannot inspect"):
                            native.native_json(runtime, tmp_path)
                        monkeypatch.setattr(native, "run", lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, "not json", ""))
                        with pytest.raises(ValueError, match="Invalid"):
                            native.native_json(runtime, tmp_path)
                    if case_id == 'test_temporary_inventory_failures_have_typed_retry_metadata':
                        error = values['error']
                        reason = values['reason']
                        calls = []
                        monkeypatch.setattr(native.shutil, "which", lambda *args, **kwargs: sys.executable)

                        def fail(argv, **kwargs):
                            calls.append(argv)
                            raise error

                        monkeypatch.setattr(native, "run", fail)
                        with pytest.raises(native.InventoryError) as caught:
                            native.native_json("codex", tmp_path)
                        assert caught.value.reason == reason and caught.value.retryable is True
                        assert caught.value.runtime == "codex" and caught.value.__cause__ is error
                        assert len(calls) == 1


def test_native_inventory_2(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_process_exit_is_retryable_but_format_errors_fail_closed', [{}]),
        ('test_uncertain_cleanup_is_nonretryable_and_preserves_owned_process_evidence', [{}]),
        ('test_runtime_inventory_outer_shape_is_validated', [{'runtime': runtime, 'payload': payload} for runtime, payload in [('claude', '[]'), ('codex', '{}'), ('grok', '{}')]]),
        ('test_semantic_snapshot_ignores_other_plugins_and_volatile_timestamps', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('native_inventory_2', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_process_exit_is_retryable_but_format_errors_fail_closed':
                        monkeypatch.setattr(native.shutil, "which", lambda *args, **kwargs: sys.executable)
                        outputs = [(3, "", "native-inventory-process-failed", True),
                                   (0, "invalid", "native-inventory-invalid-json", False),
                                   (0, "[]", "native-inventory-invalid-shape", False)]
                        for status, stdout, reason, retryable in outputs:
                            monkeypatch.setattr(native, "run", lambda argv, **kwargs: subprocess.CompletedProcess(argv, status, stdout, "failure"))
                            with pytest.raises(native.InventoryError) as caught:
                                native.native_json("codex", tmp_path)
                            assert (caught.value.reason, caught.value.retryable, caught.value.runtime) == (reason, retryable, "codex")
                    if case_id == 'test_uncertain_cleanup_is_nonretryable_and_preserves_owned_process_evidence':
                        monkeypatch.setattr(native.shutil, "which", lambda *args, **kwargs: sys.executable)
                        details = {"platform": "nt", "pid": 123, "rootStart": "456", "ownedPids": [123], "complete": False}
                        failure = cli_process.CleanupUncertain("synthetic uncertainty", details)

                        def fail(argv, **kwargs):
                            raise failure

                        monkeypatch.setattr(native, "run", fail)
                        with pytest.raises(native.InventoryError) as caught:
                            native.native_json("codex", tmp_path)
                        assert caught.value.reason == "native-inventory-cleanup-unconfirmed"
                        assert caught.value.retryable is False and caught.value.runtime == "codex"
                        assert caught.value.details == details and caught.value.__cause__ is failure
                        assert caught.value.details is not failure.details
                    if case_id == 'test_runtime_inventory_outer_shape_is_validated':
                        runtime = values['runtime']
                        payload = values['payload']
                        monkeypatch.setattr(native.shutil, "which", lambda *args, **kwargs: sys.executable)
                        monkeypatch.setattr(native, "run", lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, payload, ""))
                        assert native.native_json(runtime, tmp_path) == json.loads(payload)
                    if case_id == 'test_semantic_snapshot_ignores_other_plugins_and_volatile_timestamps':
                        path = tmp_path / "registry.json"
                        value = {
                            "plugins": {"chef@sample": [{"enabled": True, "version": "1.2.3", "installPath": "/cache/selected",
                                                            "lastUpdated": "first"}],
                                        "unrelated@sample": [{"enabled": True, "version": "2.0.0"}]},
                            "sample": {"source": {"source": "git", "url": "https://example.test/sample"}, "lastUpdated": "first"},
                            "elsewhere": {"lastUpdated": "first"},
                        }
                        path.write_text(json.dumps(value), encoding="utf-8")
                        before = native.semantic_fingerprint(path, marketplaces=["sample"])
                        value["plugins"]["chef@sample"][0]["lastUpdated"] = "second"
                        value["plugins"]["unrelated@sample"][0]["enabled"] = False
                        value["sample"]["lastUpdated"] = "second"
                        value["elsewhere"]["lastUpdated"] = "second"
                        path.write_text(json.dumps(value), encoding="utf-8")
                        assert native.semantic_fingerprint(path, marketplaces=["sample"]) == before


def test_native_inventory_3(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_selected_install_security_and_identity_changes_invalidate', [{'field': field, 'replacement': replacement} for field, replacement in [('enabled', False), ('trusted', False), ('version', '2.0.0'), ('installPath', '/cache/new'), ('source', {'path': '/new-source'})]]),
        ('test_enablement_and_blocklist_removal_are_visible', [{}]),
        ('test_metadata_projection_is_opt_in_and_manifest_bytes_are_owned', [{}]),
        ('test_environment_uses_effective_home_and_executable_instead_of_raw_path', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('native_inventory_3', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_selected_install_security_and_identity_changes_invalidate':
                        field = values['field']
                        replacement = values['replacement']
                        path = tmp_path / "installed.json"
                        record = {"id": "chef@sample", "enabled": True, "trusted": True, "version": "1.2.3",
                                  "installPath": "/cache/selected", "source": {"path": "/source"}}
                        path.write_text(json.dumps([record]), encoding="utf-8")
                        before = native.semantic_fingerprint(path)
                        record[field] = replacement
                        path.write_text(json.dumps([record]), encoding="utf-8")
                        assert native.semantic_fingerprint(path) != before
                    if case_id == 'test_enablement_and_blocklist_removal_are_visible':
                        assert native.semantic_metadata({"plugins": {"enabled": ["other", "chef"]}}) != native.semantic_metadata(
                            {"plugins": {"enabled": ["other"]}})
                        assert native.semantic_metadata({"blockedPlugins": ["chef@sample"]}) != native.semantic_metadata({"blockedPlugins": []})
                    if case_id == 'test_metadata_projection_is_opt_in_and_manifest_bytes_are_owned':
                        config, manifest = tmp_path / "config.toml", tmp_path / "plugin.json"
                        config.write_text('[plugins."chef@sample"]\nenabled=true\n[other]\nvalue=1\n', encoding="utf-8")
                        manifest.write_text('{"name":"chef","version":"1.2.3","lastUpdated":"first"}', encoding="utf-8")
                        before = native.fingerprints([config, manifest], metadata_paths=[config])
                        config.write_text('[plugins."chef@sample"]\nenabled=true\n[other]\nvalue=2\n', encoding="utf-8")
                        assert native.fingerprints([config, manifest], metadata_paths=[config]) == before
                        manifest.write_text('{"name":"chef","version":"1.2.3","lastUpdated":"second"}', encoding="utf-8")
                        assert native.fingerprints([config, manifest], metadata_paths=[config]) != before
                        config.write_text('[plugins."chef@sample"]\nenabled=false\n', encoding="utf-8")
                        assert native.fingerprints([config], metadata_paths=[config])[str(config)] != before[str(config)]
                    if case_id == 'test_environment_uses_effective_home_and_executable_instead_of_raw_path':
                        first, second = tmp_path / "first-cli", tmp_path / "second-cli"
                        first.write_bytes(b"first")
                        second.write_bytes(b"second")
                        selected = [first]
                        monkeypatch.setattr(native.shutil, "which", lambda *args, **kwargs: str(selected[0]))
                        env = {"HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "profile"),
                               "CODEX_HOME": str(tmp_path / "codex"), "PATH": "one"}
                        before = native.environment_identity(["codex"], env=env)
                        changed = {**env, "HOME": str(tmp_path / "ignored"), "PATH": "one" + os.pathsep}
                        assert native.environment_identity(["codex"], env=changed) == before
                        assert native.environment_identity(["codex"], env={**env, "CODEX_HOME": str(tmp_path / "new")}) != before
                        selected[0] = second
                        assert native.environment_identity(["codex"], env=env) != before
                        selected[0] = first
                        first.write_bytes(b"changed")
                        assert native.environment_identity(["codex"], env=env) != before


def test_native_inventory_4(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_environment_observes_unrelated_windows_shim_without_authorizing_execution', [{'shim_runtime': shim_runtime} for shim_runtime in ['claude', 'grok']]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('native_inventory_4', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    if case_id == 'test_environment_observes_unrelated_windows_shim_without_authorizing_execution':
                        shim_runtime = values['shim_runtime']
                        executable, shim = tmp_path / "codex.exe", tmp_path / (shim_runtime + ".cmd")
                        executable.write_bytes(b"selected executable")
                        shim.write_bytes(b"unsupported shim")
                        paths = {"codex": executable, shim_runtime: shim}
                        monkeypatch.setattr(native.shutil, "which", lambda name, **_: str(paths[name]) if name in paths else None)
                        monkeypatch.setattr(cli_process, "os", SimpleNamespace(name="nt"))
                        environment = {"CODEX_HOME": str(tmp_path / "selected-home"), "PATH": "fixture"}
                        before = native.environment_identity(env=environment)
                        assert before[shim_runtime]["launchIdentity"] == [{"path": native._canonical(shim), "sha256": native.fingerprint(shim)}]
                        with pytest.raises(ValueError, match="directly executable"):
                            native.native_json(shim_runtime, tmp_path, env=environment)
                        shim.write_bytes(b"changed unsupported shim")
                        changed = native.environment_identity(env=environment)
                        assert changed != before and changed["codex"] == before["codex"]
                        executable.write_bytes(b"changed selected executable")
                        current = native.environment_identity(env=environment)
                        assert current["codex"] != before["codex"]
                        assert native.environment_identity(env={**environment, "CODEX_HOME": str(tmp_path / "new-home")})[
                            "codex"] != current["codex"]
