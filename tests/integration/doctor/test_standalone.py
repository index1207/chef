"""The packaged static checks work without any project-specific extension."""

import os
import shutil
import subprocess
import sys

from tests.paths import PLUGIN_ROOT


def test_packaged_static_checks_need_no_project_registry_or_extension(tmp_path):
    plugin = tmp_path / "plugin"
    shutil.copytree(PLUGIN_ROOT, plugin, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("HAN_", "CHEF_", "CODEX_", "CLAUDE_", "GROK_", "HERMES_"))}
    env.update(HOME=str(tmp_path / "home"), USERPROFILE=str(tmp_path / "home"),
               CODEX_HOME=str(tmp_path / "home/codex"), HERMES_HOME=str(tmp_path / "home/hermes"))
    code = '''import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from chef.cli import doctor
from chef.workers import role_settings
from chef.health import cli as health
role_settings.ensure_global()
for runtime in ('claude', 'codex', 'grok', 'hermes'):
    assert health.main(['--runtime', runtime, '--repair', '--json']) == 0
    report = doctor.Report()
    doctor.check_worker_roles(report, 'plain', {}, [], runtime)
    doctor.check_registry(report, runtime)
    assert not report.failed, report.rows
root = Path(sys.argv[1]).resolve()
for name, module in sys.modules.items():
    if name.startswith('chef.') and getattr(module, '__file__', None):
        assert Path(module.__file__).resolve().is_relative_to(root)
assert not Path('state').exists()
print('Standalone static checks passed for four runtimes')
'''
    result = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(plugin)],
                            cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "four runtimes" in result.stdout
