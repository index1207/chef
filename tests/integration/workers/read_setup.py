import hashlib

import json

import os

import sys

from pathlib import Path

from types import SimpleNamespace

import pytest

from chef.workers import backends, read_operations as queries

"""Bounded queries use fictional workspaces and local provider programs."""

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def make_worker(tmp_path):
    project = tmp_path / "workspace"
    project.mkdir()
    (project / "chapter.txt").write_text("첫째 줄\n둘째 줄\n마지막 줄\n", encoding="utf-8")
    return {"cwd": str(project), "phase": "work", "role": "researcher",
            "readOperations": queries.bind({}, project)}


@pytest.fixture
def worker(tmp_path):
    return make_worker(tmp_path)

def provider_settings(tmp_path):
    script = tmp_path / "lookup.py"
    script.write_text("import json,sys\nrequest=json.load(sys.stdin)\n"
                      "assert request['request']=={'operation':'inspect'}\n"
                      "print(json.dumps({'observed':'sample'}))\n", encoding="utf-8")
    return script, {"readOnlyQueries": {"catalog": {"command": [sys.executable, str(script)],
                      "authorityFiles": {str(script): digest(script)}}}}
