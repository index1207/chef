"""Installed entry points resolve without the checkout on the path."""
import json
import shutil
import subprocess
import sys

from tests.paths import PLUGIN_ROOT
from tests.support import INSTALL_PATHS


def test_installed_commands_resolve_without_checkout(tmp_path):
    target = tmp_path / "installed plugin"
    shutil.copytree(PLUGIN_ROOT, target, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    paths = json.loads(INSTALL_PATHS.read_text(encoding="utf-8"))
    assert paths
    for relative in paths:
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(target / relative), "--help"],
            cwd=tmp_path, capture_output=True, timeout=30,
        )
        assert result.returncode == 0, (relative, result.stderr.decode("utf-8", errors="replace"))
        expected = b"--client" if relative.endswith("p4c.py") else b"usage:"
        assert expected in result.stdout, relative
