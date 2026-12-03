"""Slot extension data uses the existing formatter and current Chef host."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from chef.infrastructure import extension_host
from chef.infrastructure.errors import UsageError
from chef.slots import commands
from chef.slots.configuration import Config
from chef.workers import admission


def make_config(tmp_path, monkeypatch):
    workspace = tmp_path / "sample workspace"
    workspace.mkdir()
    monkeypatch.setattr(admission.user_config, "path", lambda: tmp_path / "preferences/config.json")
    monkeypatch.setenv("CHEF_WORKERS_HOME", str(tmp_path / "workers"))
    value = Config.__new__(Config)
    value.baseline = ""
    value.rows_path = str(tmp_path / "rows.tsv")
    value.vcs = SimpleNamespace(executable=sys.executable, baseline=lambda: "example-baseline")
    value.values = lambda name, step, namespace: {"name": name, "slot": str(workspace), "py": sys.executable,
                                                 "log": str(tmp_path / "adapter-result.json")}
    value.log_path = lambda *args: str(tmp_path / "step-output.log")
    value.timing_path = lambda *args: str(tmp_path / "timing.tsv")
    value.slot_lock_path = lambda name: str(tmp_path / "slot.lock")
    value.slot_path = lambda name: str(workspace)
    return value


@pytest.fixture
def config(tmp_path, monkeypatch):
    return make_config(tmp_path, monkeypatch)


def test_extension_step_expands_existing_placeholders_and_executes_the_current_host(config, tmp_path):
    script = tmp_path / "adapter.py"
    script.write_text(
        "import json,pathlib,sys\n"
        "pathlib.Path(sys.argv[1]).write_text(json.dumps({'args':sys.argv[2:],'cwd':str(pathlib.Path.cwd())}),encoding='utf-8')\n",
        encoding="utf-8",
    )
    descriptor = {"entrypoint": str(script), "python": "{py}",
                  "arguments": ["{log}", "{name}", "{launchMode}", "{slotLockPath}", "{slotLockOwnerPid}",
                                "{baseline}", "literal & $(no-shell)"]}
    config.before_run = [{"id": "adapter", "extension": descriptor, "cwd": "{slot}"}]
    raw = json.dumps(config.before_run)
    assert str(extension_host.PLUGIN_ROOT) not in raw
    steps = config.before_run_steps("sample", "prepare", "")
    assert steps[0].command[:4] == [sys.executable, "-I", "-B", str(extension_host.PLUGIN_ROOT / "extension_host.py")]
    assert config.baseline == "example-baseline"
    assert commands.before_run_failure(config, "sample", "prepare", "") == ""
    result = json.loads((tmp_path / "adapter-result.json").read_text(encoding="utf-8"))
    assert result["args"][0:2] == ["sample", "prepare"]
    assert result["args"][2] == str(Path(config.slot_lock_path("sample")).absolute())
    assert result["args"][-2:] == ["example-baseline", "literal & $(no-shell)"]
    assert result["cwd"] == str(Path(config.slot_path("sample")))
    assert config.before_run[0]["extension"] == descriptor, "execution must not pin a host into registration data"


def test_extension_step_uses_the_current_host_each_time(config, tmp_path, monkeypatch):
    script = tmp_path / "adapter.py"
    script.write_text("pass\n", encoding="utf-8")
    config.before_run = [{"id": "adapter", "extension": extension_host.declaration(script)}]
    previous = config.before_run_steps("sample", "prepare", "")[0].command
    monkeypatch.setattr(extension_host, "PLUGIN_ROOT", tmp_path / "another-core")
    current = config.before_run_steps("sample", "prepare", "")[0].command
    assert previous[3] != current[3]
    assert current[3] == str(tmp_path / "another-core/extension_host.py")

from tests.support import scenario


def test_slot_extension_declaration_1(tmp_path, capsys):
    # Each named row starts with a fresh directory, setup factory and patch scope.
    rows = [
        ('test_extension_cannot_coexist_with_other_step_command_forms', [{'extra': extra} for extra in [{'run': 'example'}, {'argv': ['example']}]]),
        ('test_extension_rejects_hidden_shell_or_environment_fields', [{'extra': extra} for extra in [{'env': {}}, {'environment': {}}, {'shell': True}, {'command': ['example']}]]),
        ('test_extension_step_rejects_invalid_declaration_shapes', [{'descriptor': descriptor} for descriptor in [None, {}, {'entrypoint': 'relative.py', 'arguments': 'wrong'}, {'entrypoint': 'example.py', 'arguments': [1]}, {'entrypoint': 'example.py', 'python': ''}]]),
        ('test_extension_step_preserves_the_existing_undefined_variable_error', [{}]),
    ]
    table_root = tmp_path
    for case_index, (case_id, variants) in enumerate(rows):
        for row_index, values in enumerate(variants):
            with scenario('slot_extension_declaration_1', (case_id, row_index, values)):
                with pytest.MonkeyPatch.context() as monkeypatch:
                    tmp_path = table_root / str(case_index) / str(row_index)
                    tmp_path.mkdir(parents=True)
                    capsys.readouterr()
                    config = make_config(tmp_path, monkeypatch)
                    if case_id == 'test_extension_cannot_coexist_with_other_step_command_forms':
                        extra = values['extra']
                        script = tmp_path / "adapter.py"
                        script.write_text("pass\n", encoding="utf-8")
                        config.before_run = [{"id": "adapter", "extension": extension_host.declaration(script), **extra}]
                        with pytest.raises(UsageError, match="하나만"):
                            config.before_run_steps("sample", "prepare", "")
                    if case_id == 'test_extension_rejects_hidden_shell_or_environment_fields':
                        extra = values['extra']
                        script = tmp_path / "adapter.py"
                        script.write_text("pass\n", encoding="utf-8")
                        config.before_run = [{"id": "adapter", "extension": extension_host.declaration(script), **extra}]
                        with pytest.raises(UsageError, match="extension 선언 오류"):
                            config.before_run_steps("sample", "prepare", "")
                    if case_id == 'test_extension_step_rejects_invalid_declaration_shapes':
                        descriptor = values['descriptor']
                        config.before_run = [{"id": "adapter", "extension": descriptor}]
                        with pytest.raises(UsageError, match="extension 선언이 잘못됨"):
                            config.before_run_steps("sample", "prepare", "")
                    if case_id == 'test_extension_step_preserves_the_existing_undefined_variable_error':
                        script = tmp_path / "adapter.py"
                        script.write_text("pass\n", encoding="utf-8")
                        config.before_run = [{"id": "adapter", "extension": extension_host.declaration(script, ["{unknown}"])}]
                        with pytest.raises(UsageError, match="정의 안 된 변수"):
                            config.before_run_steps("sample", "prepare", "")
