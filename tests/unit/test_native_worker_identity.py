import hashlib
import json
from pathlib import Path
from urllib.parse import quote

import pytest

from chef.runtimes.claude.session import project_dir_name
from chef.workers.native_identity import authority_files, discover_native, matches_native_hook, verify_native


OWNER = "forge-owner"
ACTOR = "review-actor"
WORKER = "assigned-worker"
ROLE = "chef:dev-small"


@pytest.fixture
def scratch(tmp_path_factory):
    # Grok embeds an encoded absolute worktree path in the native storage
    # path, which can exceed Windows MAX_PATH with a long test-name prefix.
    return tmp_path_factory.mktemp("native")


def line(value):
    return json.dumps(value, separators=(",", ":")).encode() + b"\n"


def write(path, value, *, offset=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    record = line(value)
    if offset:
        assert offset == len(line({"type": "prior"}))
    path.write_bytes((line({"type": "prior"}) if offset else b"") + record)
    return {"path": str(path), ("spawnRecordSha256" if offset else "firstRecordSha256"): hashlib.sha256(record).hexdigest(),
            **({"spawnRecordOffset": offset} if offset else {})}


def recordings(tmp_path, monkeypatch, runtime):
    project = tmp_path / "game"
    project.mkdir()
    root = str(project.resolve())
    config = tmp_path / "native-config"
    if runtime == "claude":
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
        folder = config / "projects" / project_dir_name(root)
        stem = folder / OWNER / "subagents" / ("agent-" + ACTOR)
        parent = write(folder / (OWNER + ".jsonl"), {"sessionId": OWNER, "type": "assistant", "isSidechain": False,
                       "cwd": root, "message": {"role": "assistant", "content": [
                           {"type": "tool_use", "id": "tool_native", "name": "Agent", "input": {"subagent_type": ROLE}}]}},
                       offset=len(line({"type": "prior"})))
        child = write(stem.with_suffix(".jsonl"), {"sessionId": OWNER, "agentId": ACTOR, "isSidechain": True,
                                               "type": "user", "cwd": root, "parentUuid": None})
        meta = stem.with_suffix(".meta.json")
        write(meta, {"agentType": ROLE, "spawnDepth": 1, "isBuiltIn": False, "toolUseId": "tool_native", "finished": False})
        hook = {"session_id": OWNER, "agent_id": ACTOR, "agent_type": ROLE, "cwd": root}
    elif runtime == "codex":
        monkeypatch.setenv("CODEX_HOME", str(config))
        folder = config / "sessions" / "2040" / "03" / "12"
        parent = write(folder / ("rollout-" + OWNER + ".jsonl"), {"type": "session_meta",
                       "payload": {"id": OWNER, "source": "cli", "cwd": root}})
        child = write(folder / ("rollout-" + ACTOR + ".jsonl"), {"type": "session_meta", "payload": {"id": ACTOR,
                      "agent_role": ROLE, "session_id": OWNER, "cwd": root, "thread_source": "subagent",
                      "source": {"subagent": {"thread_spawn": {"parent_thread_id": OWNER, "agent_role": ROLE}}}}})
        meta = None
        hook = {"session_id": OWNER, "agent_id": ACTOR, "cwd": root}
    else:
        monkeypatch.setenv("GROK_HOME", str(config))
        folder = config / "sessions" / quote(root, safe="")
        launch = {"parent_session_id": OWNER, "child_session_id": WORKER, "subagent_id": ACTOR,
                  "attempt_id": "native.attempt", "subagent_type": ROLE}
        parent = write(folder / OWNER / "updates.jsonl", {"params": {"sessionId": OWNER,
                       "update": {"sessionUpdate": "subagent_spawned", **launch}}},
                       offset=len(line({"type": "prior"})))
        child = write(folder / WORKER / "updates.jsonl", {"params": {"sessionId": WORKER, "update": {}}})
        meta = folder / OWNER / "subagents" / ACTOR / "meta.json"
        write(meta, {**launch, "child_cwd": root, "status": "running"})
        hook = {"sessionId": WORKER, "subagentType": ROLE, "transcriptPath": child["path"],
                "cwd": root, "workspaceRoot": root}
    binding = {"kind": "chef-native", "runtime": runtime, "session": OWNER, "agentId": ACTOR,
               "nativeRole": ROLE, "metadata": child}
    options = {"workspace": root, "owner_session": OWNER, "owner_runtime": runtime, "native_role": ROLE}
    return binding, parent, options, hook, meta


@pytest.mark.parametrize("runtime,worker_session", [("claude", OWNER), ("codex", ACTOR), ("grok", WORKER)])
def test_real_native_shapes_bind_owner_and_worker(scratch, monkeypatch, runtime, worker_session):
    binding, owner, options, hook, _ = recordings(scratch, monkeypatch, runtime)
    actor = verify_native(binding, owner, **options)
    assert (actor["ownerSession"], actor["runtime"], actor["workerSession"], actor["agentId"], actor["nativeRole"]) == (
        OWNER, runtime, worker_session, ACTOR, ROLE)
    assert matches_native_hook(actor, hook, runtime=runtime)
    assert not matches_native_hook(actor, hook, runtime="hermes")
    assert not matches_native_hook(actor, {**hook, "cwd": str(scratch)}, runtime=runtime)
    assert not matches_native_hook(actor, {**hook, "agent_type": "review-only"}, runtime=runtime)
    assert not matches_native_hook(actor, {**hook, "transcript_path": str(scratch / "other.jsonl")}, runtime=runtime)
    assert not matches_native_hook(actor, {**hook, "han_worker": {"backend": runtime}}, runtime=runtime)
    assert not matches_native_hook({**actor, "evidence": None}, hook, runtime=runtime)
    with pytest.raises(ValueError):
        verify_native(binding, owner, **{**options, "owner_runtime": {"claude": "codex", "codex": "grok", "grok": "claude"}[runtime]})
    for key, value in (("agentId", "wrong-agent"), ("nativeRole", "not-author"), ("workerSession", "wrong-session")):
        with pytest.raises((OSError, ValueError)):
            verify_native({**binding, key: value}, owner, **options)


@pytest.mark.parametrize("runtime", ["claude", "codex", "grok"])
def test_append_only_evidence_and_mutable_lifecycle_metadata(scratch, monkeypatch, runtime):
    binding, owner, options, _, meta = recordings(scratch, monkeypatch, runtime)
    expected = verify_native(binding, owner, **options)
    for proof in (owner, binding["metadata"]):
        with open(proof["path"], "ab") as stream:
            stream.write(line({"type": "later"}))
    if meta:
        data = json.loads(meta.read_bytes())
        write(meta, {**data, "finished": True, "status": "completed"})
    assert verify_native(binding, owner, **options) == expected
    if meta:
        key = "toolUseId" if runtime == "claude" else "attempt_id"
        write(meta, {**data, key: "other-attempt"})
        with pytest.raises(ValueError):
            verify_native(binding, owner, **options)
        write(meta, data)
    with pytest.raises(ValueError, match="original native metadata changed"):
        verify_native({**binding, "metadata": {**binding["metadata"], "firstRecordSha256": "0" * 64}}, owner, **options)


@pytest.mark.parametrize("runtime", ["claude", "grok"])
def test_copied_records_and_non_boundary_offsets_are_rejected(scratch, monkeypatch, runtime):
    binding, owner, options, _, _ = recordings(scratch, monkeypatch, runtime)
    copied = scratch / "untrusted.jsonl"
    copied.write_bytes(Path(owner["path"]).read_bytes())
    with pytest.raises(ValueError, match="canonical native transcript|native workspace session store"):
        verify_native(binding, {**owner, "path": str(copied)}, **options)
    with pytest.raises(ValueError, match="record boundary"):
        verify_native(binding, {**owner, "spawnRecordOffset": owner["spawnRecordOffset"] - 1}, **options)


def test_grok_hook_cannot_be_proven_with_a_role_label_alone(scratch, monkeypatch):
    binding, owner, options, hook, _ = recordings(scratch, monkeypatch, "grok")
    actor = verify_native(binding, owner, **options)
    for changed in ({"sessionId": OWNER}, {"session_id": "forged"}, {"transcriptPath": owner["path"]},
                    {"agentId": "forged"}, {"workspaceRoot": str(scratch)}, {"subagentType": ""}):
        assert not matches_native_hook(actor, {**hook, **changed}, runtime="grok")
    assert matches_native_hook(actor, {**hook, "session_id": WORKER, "agent_id": "subagentType:" + ROLE}, runtime="grok")


def test_claude_original_store_survives_the_owner_changing_workspace(scratch, monkeypatch):
    binding, owner, options, hook, worker_meta = recordings(scratch, monkeypatch, "claude")
    old_folder = Path(owner["path"]).parent
    moved_to = old_folder.with_name("previous-project")
    old_folder.rename(moved_to)
    owner["path"] = str(moved_to / Path(owner["path"]).name)
    worker = moved_to / Path(binding["metadata"]["path"]).relative_to(old_folder)
    binding["metadata"]["path"] = str(worker)
    actor = verify_native(binding, owner, **options)
    assert matches_native_hook(actor, {**hook, "transcript_path": owner["path"],
                                        "agent_transcript_path": str(worker)}, runtime="claude")
    assert not matches_native_hook(actor, {**hook, "agent_transcript_path": owner["path"]}, runtime="claude")


def test_legacy_codex_records_remain_readable_but_new_proofs_use_native_store(scratch, monkeypatch):
    binding, owner, options, _, _ = recordings(scratch, monkeypatch, "codex")
    copy = scratch / "original-format.jsonl"
    copy.write_bytes(Path(binding["metadata"]["path"]).read_bytes())
    binding["metadata"]["path"] = str(copy)
    with pytest.raises(ValueError, match="native session store"):
        verify_native(binding, owner, **options)
    binding.pop("kind")
    assert verify_native(binding, owner, **{**options, "owner_runtime": ""})["runtime"] == "codex"
    assert all(path.is_file() for path in authority_files())


@pytest.mark.parametrize("runtime", ["claude", "codex", "grok"])
def test_discovery_emits_real_beginning_and_spawn_record_proofs(scratch, monkeypatch, runtime):
    binding, owner, options, _, _ = recordings(scratch, monkeypatch, runtime)
    value = discover_native(**options, agent_id=ACTOR)
    assert value["actorBinding"] == binding
    assert value["ownerMetadata"] == owner
    assert value["principal"] == verify_native(binding, owner, **options)
    with pytest.raises((OSError, ValueError)):
        discover_native(**options, agent_id="not-spawned")


def test_discovery_rejects_ambiguous_codex_rollouts(scratch, monkeypatch):
    binding, owner, options, _, _ = recordings(scratch, monkeypatch, "codex")
    owner_path = Path(owner["path"])
    owner_path.with_name("duplicate-" + OWNER + ".jsonl").write_bytes(owner_path.read_bytes())
    with pytest.raises(ValueError, match="More than one native owner transcript"):
        discover_native(**options, agent_id=ACTOR)


def test_codex_discovery_uses_record_identity_instead_of_filename(scratch, monkeypatch):
    binding, owner, options, _, _ = recordings(scratch, monkeypatch, "codex")
    owner_path = Path(owner["path"])
    alternate = owner_path.with_name("rollout-" + OWNER + "_archive-id.jsonl")
    owner_path.rename(alternate)
    actor_path = Path(binding["metadata"]["path"])
    actor_path.rename(actor_path.with_name("rollout-" + ACTOR + "_" + OWNER + ".jsonl"))
    result = discover_native(**options, agent_id=ACTOR)
    assert result["ownerMetadata"]["path"] == str(alternate)
