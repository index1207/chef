import hashlib

import io

import json

import os

import subprocess

import sys

from types import SimpleNamespace

import pytest

from chef.guards import mission

from chef.locations import PLUGIN_ROOT

from chef.mission.state import readonly_arguments

from chef.runtimes import hooks

from chef.workers import context, read_operations, verification

"""Role workers execute one bound verification and receive native hook JSON."""

WORKER_READ_COMMANDS = [
    ["status"], ["context"], ["ledger", "audit"], ["transcripts"], ["unit", "list"],
    ["review-open", "Q1"], ["document", "list"], ["document", "check", "draft.json"],
    ["plan", "template", "Q1"], ["plan", "show", "Q1"], ["plan", "presets"],
    ["question", "preview", "--input", "draft.json"], ["question", "reply-template", "confirm-A"],
    ["question", "show", "confirm-A"], ["question", "check"],
    ["question", "preflight", "--input", "draft.json"], ["schema"], ["brief", "Q1"],
    ["handoff", "Q1", "--summary", "fixture", "--detail", "draft.json"],
    ["reference", "show", "--input", "references.json"],
    ["reference", "check", "--input", "references.json"],
]

def owner_arguments(worker):
    owner = worker["owner"]
    return ["--project", worker["cwd"], "--runtime", owner["runtime"], "--mission", owner["mission"]]

def wrong_selector(worker, flag):
    if flag == "--project":
        return os.path.dirname(worker["cwd"])
    if flag == "--runtime":
        return "codex" if worker["owner"]["runtime"] != "codex" else "claude"
    return "other-mission"

def read_arguments(operation, selectors, unified):
    # Unified dispatch consumes mission before sending this same state namespace.
    if unified:
        return (["mission", *operation] if operation[0] in ("status", "context") else operation) + selectors
    return selectors + operation

def make_worker(tmp_path):
    plan = tmp_path / "state/garden/plan.json"
    plan.parent.mkdir(parents=True)
    plan.write_text('{"commands":[{"argv":["checker"]}]}', encoding="utf-8")
    data = {"role": "verifier", "phase": "work", "cwd": str(tmp_path), "guard": None,
            "owner": {"runtime": "codex", "session": "owner", "mission": "garden",
                      "state": str(tmp_path / "state"), "files": [],
                      "verification": {"unit": "Q1", "path": str(plan),
                                       "sha256": hashlib.sha256(plan.read_bytes()).hexdigest()}}}
    data["readOperations"] = read_operations.bind({}, str(tmp_path))
    return data


@pytest.fixture
def worker(tmp_path):
    return make_worker(tmp_path)

def command(data, unified=False):
    plan = data["owner"]["verification"]["path"]
    script = verification.UNIFIED if unified else verification.LEGACY
    arguments = (f'verify Q1 --plan "{plan}" --runtime codex --mission garden --project "{data["cwd"]}"' if unified
                 else f'--runtime codex --mission garden --project "{data["cwd"]}" verify Q1 --plan "{plan}"')
    return f'"{sys.executable}" "{script}" {arguments}'

def payload(data, text, tool="Bash"):
    return {"han_worker": data, "cwd": data["cwd"], "tool_name": tool,
            "tool_input": {"command": text}}
