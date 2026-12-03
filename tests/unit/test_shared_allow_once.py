"""Invented guard participants exercise the common one-invocation broker."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from chef.guards import allow_once as broker
from chef.guards import mission
from chef.guards.contracts import Active
from tests.paths import PLUGIN_ROOT


def make_invocation(tmp_path):
    active = Active("m-demo", "owner-demo", "2026-01-01T00:00:00Z", runtime="claude")
    state = tmp_path / "state"
    mission.write_active(state, active)
    folder = state / active.id
    folder.mkdir()
    command = "widget publish --draft 17"
    payload = {
        "han_runtime": "claude", "session_id": active.session,
        "cwd": str(tmp_path), "tool_name": "Bash", "tool_use_id": "call-demo",
        "tool_input": {"command": command},
    }
    config = {"guard": {"allowOnceParticipants": ["chef-mission", "alpha"]}}
    (folder / "allow-once").write_bytes((command + "\n").encode())
    return state, active, payload, config


@pytest.fixture
def invocation(tmp_path):
    return make_invocation(tmp_path)


def use(invocation, participant="chef-mission", **options):
    state, active, payload, config = invocation
    return broker.consume_shared_allow_once(
        state, active.id, options.pop("command", payload["tool_input"]["command"]),
        payload=options.pop("payload", payload), participant=participant,
        participants=options.pop("participants", config["guard"]["allowOnceParticipants"]),
        active=options.pop("active", active), config=options.pop("config", config), **options,
    )


def token(invocation):
    return invocation[0] / invocation[1].id / "allow-once"






















def test_concurrent_distinct_participants_share_only_one_token(invocation):
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda name: use(invocation, name), ["chef-mission", "alpha"]))
    assert results == [True, True]
    assert token(invocation).read_bytes() == b""
    assert len(list((token(invocation).parent / "allow-once.receipts").glob("*.json"))) == 1


def test_concurrent_same_participant_has_one_winner(invocation):
    def attempt(_):
        try:
            return use(invocation)
        except broker.SharedAllowOnceError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == [False, True]
























@pytest.mark.parametrize("names,expected", [(["chef-mission", "alpha"], [True, True]), (["alpha", "alpha"], [False, True])])
def test_independent_hook_processes_share_kernel_lock(invocation, names, expected):
    state, active, payload, config = invocation
    start = state / "start-fixture"
    script = """
import json, sys, time
from pathlib import Path
from chef.guards import allow_once as broker, mission
state, participant, payload, config, start = json.loads(sys.argv[1])
deadline = time.monotonic() + 10
while not Path(start).exists():
    if time.monotonic() > deadline:
        raise TimeoutError('fixture start')
    time.sleep(0.01)
try:
    result = broker.consume_shared_allow_once(state, 'm-demo', payload['tool_input']['command'], payload=payload,
        participant=participant, participants=config['guard']['allowOnceParticipants'], active=mission.read_active(state), config=config)
except broker.SharedAllowOnceError:
    result = False
print(json.dumps(result))
"""
    env = {**os.environ, "PYTHONPATH": str(PLUGIN_ROOT)}
    processes = [subprocess.Popen(
        [sys.executable, "-B", "-c", script, json.dumps([str(state), name, payload, config, str(start)])],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    ) for name in names]
    start.touch()
    results = []
    try:
        for process in processes:
            stdout, stderr = process.communicate(timeout=15)
            assert process.returncode == 0, stderr.decode()
            results.append(json.loads(stdout))
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
    assert sorted(results) == expected
    assert token(invocation).read_bytes() == b""

from tests.support import scenario
