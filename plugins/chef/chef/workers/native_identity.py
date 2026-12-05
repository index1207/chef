"""Verify native worker evidence without interpreting project authorization."""

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
from urllib.parse import unquote

from chef.infrastructure.paths import inside_real_root, same_literal_path, same_path
from chef.runtimes.grok.transcript import grok_home


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", re.ASCII)
_ATTEMPT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", re.ASCII)
_SHA = re.compile(r"[a-f0-9]{64}", re.ASCII)
_MAX_RECORD = 4 * 1024 * 1024
_MAX_METADATA = 64 * 1024
_MAX_DISCOVERY_BYTES = 128 * 1024 * 1024


def _object(value, what):
    if not isinstance(value, dict):
        raise ValueError(what + " must be an object")
    return value


def _identifier(value, what):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(what + " must be a literal native identifier")
    return value


def _canonical_file(value, what):
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError(what + " needs an absolute path")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(what + " needs a canonical absolute path")
    resolved = path.resolve(strict=True)
    if not resolved.is_file() or not same_literal_path(path, resolved):
        raise ValueError(what + " must be a regular, nonredirected file")
    return resolved


def _file(proof, what, expected=None):
    proof = _object(proof, what)
    path = _canonical_file(proof.get("path"), what)
    if expected is not None and not same_literal_path(path, expected):
        raise ValueError(what + " is not the canonical native transcript")
    return path


def _record(proof, what, *, sha_key, offset_key=None, expected=None):
    path = _file(proof, what, expected)
    offset = proof.get(offset_key) if offset_key else 0
    sha = proof.get(sha_key)
    if type(offset) is not int or offset < 0 or not isinstance(sha, str) or not _SHA.fullmatch(sha):
        raise ValueError(what + " needs a byte offset and SHA-256")
    with path.open("rb") as stream:
        if offset:
            stream.seek(offset - 1)
            if stream.read(1) != b"\n":
                raise ValueError(what + " offset is not at a record boundary")
        raw = stream.readline(_MAX_RECORD + 1)
    if (len(raw) > _MAX_RECORD or not raw.endswith(b"\n")
            or not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), sha)):
        raise ValueError(what + " original native metadata changed")
    return _object(json.loads(raw.decode("utf-8-sig")), what), {
        "path": str(path), "offset": offset, "sha256": sha,
    }


def _metadata(path):
    path = _canonical_file(str(path), "Native worker metadata")
    with path.open("rb") as stream:
        raw = stream.read(_MAX_METADATA + 1)
    if len(raw) > _MAX_METADATA:
        raise ValueError("Native worker metadata exceeds its size limit")
    return _object(json.loads(raw.decode("utf-8-sig")), "Native worker metadata")


def _workspace(value, workspace):
    return isinstance(value, str) and same_literal_path(value, workspace) and same_path(value, workspace)


def _home(name, default):
    home = Path(os.environ.get(name) or Path.home() / default)
    if not home.is_absolute():
        raise ValueError("Native configuration root must be absolute")
    return home.resolve(strict=True)


def _codex(binding, owner_metadata, workspace, owner, actor, role):
    legacy = binding.get("kind") is None
    evidence = {}
    rows = {}
    for key, proof in (("owner", owner_metadata), ("worker", binding.get("metadata"))):
        row, evidence[key] = _record(proof, key, sha_key="firstRecordSha256")
        if not legacy:
            root = _home("CODEX_HOME", ".codex") / "sessions"
            path = Path(evidence[key]["path"])
            if path.suffix != ".jsonl" or not path.is_relative_to(root):
                raise ValueError("Codex worker evidence must come from the native session store")
        if row.get("type") != "session_meta":
            raise ValueError(key + " has no native session metadata")
        rows[key] = _object(row.get("payload"), key + " session metadata")
    parent, child = rows["owner"], rows["worker"]
    spawn = _object(_object(_object(child.get("source"), "Codex worker source").get("subagent"),
                            "Codex worker source").get("thread_spawn"), "Codex worker spawn")
    if (child.get("id"), child.get("agent_role"), spawn.get("parent_thread_id"), spawn.get("agent_role")) != (
            actor, role, owner, role) or not _workspace(child.get("cwd"), workspace):
        raise ValueError("Native Codex worker role, parent or workspace differs")
    for key, expected in (("session_id", owner), ("parent_thread_id", owner), ("thread_source", "subagent")):
        if key in child and child[key] != expected:
            raise ValueError("Native Codex worker metadata disagrees with its spawn")
    if (parent.get("id") != owner or not isinstance(parent.get("source"), str) or not parent["source"]
            or parent.get("parent_thread_id") is not None or parent.get("thread_source", "user") != "user"
            or parent.get("session_id", owner) != owner or (not legacy and not _workspace(parent.get("cwd"), workspace))):
        raise ValueError("Native Codex owner must be the non-subagent mission session")
    return actor, evidence


def _claude(binding, owner_metadata, workspace, owner, actor, role):
    # Claude can launch a worker after changing cwd without moving the
    # owner's transcript. Use the original project directory and require the
    # actual launch and initial child records to name the trusted workspace.
    base = _home("CLAUDE_CONFIG_DIR", ".claude") / "projects"
    parent_path = _file(owner_metadata, "Claude owner")
    project = parent_path.parent
    if project.parent != base or parent_path.name != owner + ".jsonl":
        raise ValueError("Claude owner transcript is not in the canonical native transcript store")
    parent, owner_proof = _record(owner_metadata, "Claude owner", sha_key="spawnRecordSha256",
                                  offset_key="spawnRecordOffset", expected=parent_path)
    stem = project / owner / "subagents" / ("agent-" + actor)
    child, child_proof = _record(binding.get("metadata"), "Claude worker", sha_key="firstRecordSha256",
                                 expected=stem.with_suffix(".jsonl"))
    meta = _metadata(stem.with_suffix(".meta.json"))
    tool_id = _identifier(meta.get("toolUseId"), "Claude spawn tool ID")
    if (meta.get("agentType") != role or meta.get("isBuiltIn") is not False
            or type(meta.get("spawnDepth")) is not int or meta["spawnDepth"] != 1):
        raise ValueError("Native Claude worker role or nesting differs")
    if ((child.get("sessionId"), child.get("agentId"), child.get("type")) != (owner, actor, "user")
            or child.get("isSidechain") is not True or child.get("parentUuid") is not None
            or not _workspace(child.get("cwd"), workspace)):
        raise ValueError("Native Claude worker session, identity or workspace differs")
    if ((parent.get("sessionId"), parent.get("type")) != (owner, "assistant")
            or parent.get("isSidechain") is not False or not _workspace(parent.get("cwd"), workspace)):
        raise ValueError("Native Claude owner record is not in the mission workspace")
    message = _object(parent.get("message"), "Claude owner message")
    content = message.get("content")
    matches = ([entry for entry in content if isinstance(entry, dict) and entry.get("id") == tool_id]
               if isinstance(content, list) else [])
    if len(matches) != 1 or message.get("role") != "assistant":
        raise ValueError("Native Claude owner did not spawn the observed worker")
    launch = matches[0]
    if (launch.get("type") != "tool_use" or launch.get("name") not in ("Agent", "Task")
            or _object(launch.get("input"), "Claude spawn input").get("subagent_type") != role):
        raise ValueError("Native Claude spawn does not select the assigned role")
    return owner, {"owner": owner_proof, "worker": child_proof, "toolUseId": tool_id}


def _grok(binding, owner_metadata, workspace, owner, actor, role):
    base = Path(grok_home())
    if not base.is_absolute():
        raise ValueError("Native configuration root must be absolute")
    base = base.resolve(strict=True) / "sessions"
    parent_path = _file(owner_metadata, "Grok owner")
    project = parent_path.parent.parent
    if (parent_path.name != "updates.jsonl" or parent_path.parent.name != owner or project.parent != base
            or not _workspace(unquote(project.name), workspace)):
        raise ValueError("Grok owner transcript is not in the native workspace session store")
    parent, owner_proof = _record(owner_metadata, "Grok owner", sha_key="spawnRecordSha256",
                                  offset_key="spawnRecordOffset", expected=parent_path)
    params = _object(parent.get("params"), "Grok owner update")
    launch = _object(params.get("update"), "Grok native spawn")
    child_session = _identifier(launch.get("child_session_id"), "Grok child session")
    attempt = launch.get("attempt_id")
    if not isinstance(attempt, str) or not _ATTEMPT.fullmatch(attempt):
        raise ValueError("Grok launch attempt must be a literal native identifier")
    keys = ("subagent_id", "parent_session_id", "child_session_id", "attempt_id", "subagent_type")
    expected = (actor, owner, child_session, attempt, role)
    if (params.get("sessionId") != owner or launch.get("sessionUpdate") != "subagent_spawned"
            or child_session == owner or tuple(launch.get(key) for key in keys) != expected):
        raise ValueError("Native Grok owner did not spawn the assigned worker")
    meta = _metadata(project / owner / "subagents" / actor / "meta.json")
    if tuple(meta.get(key) for key in keys) != expected or not _workspace(meta.get("child_cwd"), workspace):
        raise ValueError("Native Grok worker attempt, role or workspace differs")
    child, child_proof = _record(binding.get("metadata"), "Grok worker", sha_key="firstRecordSha256",
                                 expected=project / child_session / "updates.jsonl")
    if _object(child.get("params"), "Grok child session record").get("sessionId") != child_session:
        raise ValueError("Native Grok worker transcript belongs to another session")
    return child_session, {"owner": owner_proof, "worker": child_proof, "attemptId": attempt}


_VERIFIERS = {"claude": _claude, "codex": _codex, "grok": _grok}


def verify_native(binding, owner_metadata, *, workspace, owner_session, owner_runtime, native_role=None):
    """Bind an observed native child/role to the active owner, not a caller assertion.

    An out-of-process backend uses a managed lease instead. Existing Codex
    first-record proofs retain their historical shape during migration.
    """
    binding = _object(binding, "Native worker binding")
    runtime = binding.get("runtime")
    kind = binding.get("kind")
    if not isinstance(runtime, str) or runtime not in _VERIFIERS:
        raise ValueError("This runtime has no supported native worker identity proof")
    legacy = kind is None and runtime == "codex"
    if (not legacy and kind != "chef-native") or (runtime != owner_runtime and not (legacy and not owner_runtime)):
        raise ValueError("Native worker proof requires the actual runtime of the active owner")
    owner = _identifier(owner_session, "Native owner session")
    actor = _identifier(binding.get("agentId"), "Native worker identity")
    role = binding.get("nativeRole")
    if (binding.get("session") != owner or actor == owner or not isinstance(role, str) or not role or role.strip() != role
            or len(role) > 128 or any(ord(char) < 32 for char in role) or (native_role is not None and role != native_role)):
        raise ValueError("Native worker must match the assigned owner, actor and role")
    if not isinstance(workspace, (str, os.PathLike)):
        raise ValueError("Native worker proof requires an existing absolute workspace")
    root = Path(workspace)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("Native worker proof requires an existing absolute workspace")
    worker_session, evidence = _VERIFIERS[runtime](binding, owner_metadata, root.resolve(), owner, actor, role)
    if "workerSession" in binding and binding["workerSession"] != worker_session:
        raise ValueError("Native worker session differs from its observed session")
    return {"runtime": runtime, "ownerRuntime": owner_runtime or runtime, "ownerSession": owner,
            "workerSession": worker_session, "agentId": actor, "nativeRole": role,
            "workspace": str(root.resolve()), "evidence": evidence}


def authority_files():
    """Native identity implementation and the path/store adapters it trusts."""
    from chef.infrastructure import paths
    from chef.runtimes.grok import transcript

    return tuple(Path(value).resolve(strict=True) for value in (
        __file__, paths.__file__, transcript.__file__,
    ))


def _observed(payload, *keys):
    values = [payload.get(key) for key in keys if key in payload]
    if not values or any(not isinstance(value, str) or value != values[0] for value in values):
        return None
    return values[0]


def _observed_workspace(payload, workspace):
    cwd = payload.get("cwd") or payload.get("workspaceRoot")
    if not isinstance(cwd, str) or not Path(cwd).is_absolute() or not Path(cwd).is_dir():
        return False
    if "workspaceRoot" in payload and not _workspace(payload["workspaceRoot"], workspace):
        return False
    return _workspace(cwd, workspace) or inside_real_root(workspace, cwd)


def matches_native_hook(actor, payload, *, runtime):
    """Compare a verified native principal with the installed host's actual hook call."""
    if (not isinstance(actor, dict) or not isinstance(payload, dict) or not isinstance(runtime, str)
            or runtime not in _VERIFIERS or actor.get("runtime") != runtime or not actor.get("workspace")
            or payload.get("han_worker") or payload.get("han_hermes_worker")):
        return False
    workspace = actor["workspace"]
    session = _observed(payload, "session_id", "sessionId")
    agent = _observed(payload, "agent_id", "agentId")
    claimed_roles = [payload[key] for key in ("agent_type", "agentType", "subagentType") if key in payload]
    if (not session or not isinstance(actor.get("agentId"), str) or not actor["agentId"]
            or not isinstance(actor.get("nativeRole"), str) or not actor["nativeRole"]
            or not isinstance(workspace, str) or not Path(workspace).is_absolute()
            or any(role != actor["nativeRole"] for role in claimed_roles)
            or not _observed_workspace(payload, workspace)):
        return False
    if runtime == "grok":
        # Grok dispatches the hook from the child session rather than
        # transmitting a stable owner/agent tuple on every tool call.
        if (session != actor.get("workerSession") or not claimed_roles
                or ("agentId" in payload and agent != actor["agentId"])
                or ("agent_id" in payload and agent not in (actor["agentId"], "subagentType:" + actor["nativeRole"]))):
            return False
        path = _observed(payload, "transcript_path", "transcriptPath")
        try:
            expected = actor["evidence"]["worker"]["path"]
            return bool(path and same_literal_path(_canonical_file(path, "Grok hook transcript"), expected))
        except (OSError, ValueError, KeyError, TypeError):
            return False
    if session != actor.get("ownerSession") or agent != actor["agentId"]:
        return False
    # Some native versions omit transcript paths on child calls. When
    # present, the owner transcript field can refer to either session, but an
    # explicit child transcript must identify the assigned worker.
    evidence = actor.get("evidence")
    if not isinstance(evidence, dict):
        return False
    for keys, expected in (
        (("transcript_path", "transcriptPath"), ("owner", "worker")),
        (("agent_transcript_path", "agentTranscriptPath"), ("worker",)),
    ):
        if not any(payload.get(key) for key in keys):
            continue
        path = _observed(payload, *keys)
        if not path or not any(isinstance(evidence.get(key), dict) and same_literal_path(path, evidence[key].get("path"))
                               for key in expected):
            return False
    return True


def _unique(paths, what):
    found = None
    for candidate in paths:
        if candidate.is_file():
            if found is not None:
                raise ValueError("More than one native " + what + " transcript matches")
            found = _canonical_file(str(candidate), what)
    if found is None:
        raise ValueError("Native " + what + " transcript is not available yet")
    return found


def _first_proof(path):
    path = _canonical_file(str(path), "Native transcript")
    with path.open("rb") as stream:
        raw = stream.readline(_MAX_RECORD + 1)
    if len(raw) > _MAX_RECORD or not raw.endswith(b"\n"):
        raise ValueError("Native transcript has no complete first record")
    return {"path": str(path), "firstRecordSha256": hashlib.sha256(raw).hexdigest()}


def _spawn_proof(path, token, predicate):
    """Locate an immutable launch record without returning conversation content."""
    marker = token.encode("ascii")
    found = None
    with path.open("rb") as stream:
        while stream.tell() <= _MAX_DISCOVERY_BYTES:
            offset = stream.tell()
            raw = stream.readline(_MAX_RECORD + 1)
            if not raw:
                break
            if len(raw) > _MAX_RECORD:
                while raw and not raw.endswith(b"\n") and stream.tell() <= _MAX_DISCOVERY_BYTES:
                    raw = stream.readline(_MAX_RECORD + 1)
                continue
            if not raw.endswith(b"\n"):
                break
            if marker not in raw:
                continue
            try:
                matches = predicate(json.loads(raw.decode("utf-8-sig")))
            except (ValueError, AttributeError, TypeError):
                continue
            if matches:
                if found is not None:
                    raise ValueError("More than one native spawn record matches the worker")
                found = {"path": str(path), "spawnRecordOffset": offset,
                         "spawnRecordSha256": hashlib.sha256(raw).hexdigest()}
        else:
            raise ValueError("Native transcript exceeds the bounded discovery size")
    if found is None:
        raise ValueError("Native owner spawn record is not available yet")
    return found


def _discover_codex(workspace, owner, actor):
    del workspace  # The verifier checks both records against the actual workspace.
    store = _home("CODEX_HOME", ".codex") / "sessions"

    def paths(session):
        # Imported/resumed rollouts can append a second ID to the filename.
        # Only the canonical first record determines which session owns it.
        for path in store.glob("*/*/*/*" + session + "*.jsonl"):
            try:
                path = _canonical_file(str(path), "Codex native transcript")
                with path.open("rb") as stream:
                    raw = stream.readline(_MAX_RECORD + 1)
                if len(raw) > _MAX_RECORD or not raw.endswith(b"\n"):
                    continue
                row = _object(json.loads(raw.decode("utf-8-sig")), "Codex native transcript record")
                payload = _object(row.get("payload"), "Codex native session metadata")
            except (OSError, ValueError):
                continue
            if row.get("type") == "session_meta" and payload.get("id") == session:
                yield path

    return _first_proof(_unique(paths(owner), "owner")), _first_proof(_unique(paths(actor), "worker"))


def _discover_claude(workspace, owner, actor):
    del workspace  # The launch may occur after the coordinator changes cwd.
    base = _home("CLAUDE_CONFIG_DIR", ".claude") / "projects"
    leaf = "agent-" + actor
    candidates = (parent for parent in base.glob("*/" + owner + ".jsonl")
                  if (parent.parent / owner / "subagents" / (leaf + ".meta.json")).is_file())
    parent = _unique(candidates, "owner")
    stem = parent.parent / owner / "subagents" / leaf
    meta = _metadata(stem.with_suffix(".meta.json"))
    token = _identifier(meta.get("toolUseId"), "Claude spawn tool ID")

    def launched(record):
        if record.get("type") != "assistant" or record.get("sessionId") != owner:
            return False
        content = (record.get("message") or {}).get("content")
        return isinstance(content, list) and any(isinstance(node, dict) and node.get("id") == token for node in content)

    return _spawn_proof(parent, token, launched), _first_proof(stem.with_suffix(".jsonl"))


def _discover_grok(workspace, owner, actor):
    base = Path(grok_home())
    if not base.is_absolute():
        raise ValueError("Native configuration root must be absolute")
    base = base.resolve(strict=True) / "sessions"
    candidates = (parent for parent in base.glob("*/" + owner + "/updates.jsonl")
                  if _workspace(unquote(parent.parent.parent.name), workspace))
    parent = _unique(candidates, "owner")
    meta = _metadata(parent.parent / "subagents" / actor / "meta.json")
    child = _identifier(meta.get("child_session_id"), "Grok child session")
    attempt = meta.get("attempt_id")

    def launched(record):
        params = record.get("params") or {}
        update = params.get("update") or {}
        return (params.get("sessionId") == owner and update.get("sessionUpdate") == "subagent_spawned"
                and update.get("subagent_id") == actor and update.get("attempt_id") == attempt)

    return _spawn_proof(parent, actor, launched), _first_proof(parent.parent.parent / child / "updates.jsonl")


_DISCOVER = {"claude": _discover_claude, "codex": _discover_codex, "grok": _discover_grok}


def discover_native(*, workspace, owner_session, owner_runtime, agent_id, native_role):
    """Read canonical host records and prepare a verifiable native actor binding."""
    if not isinstance(owner_runtime, str) or owner_runtime not in _DISCOVER:
        raise ValueError("This runtime has no supported native worker identity proof")
    owner = _identifier(owner_session, "Native owner session")
    actor = _identifier(agent_id, "Native worker identity")
    if owner == actor:
        raise ValueError("Native worker must be distinct from its owner")
    if not isinstance(workspace, (str, os.PathLike)):
        raise ValueError("Native worker proof requires an existing absolute workspace")
    root = Path(workspace)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("Native worker proof requires an existing absolute workspace")
    owner_metadata, worker_metadata = _DISCOVER[owner_runtime](root.resolve(), owner, actor)
    binding = {"kind": "chef-native", "runtime": owner_runtime, "session": owner, "agentId": actor,
               "nativeRole": native_role, "metadata": worker_metadata}
    principal = verify_native(binding, owner_metadata, workspace=root, owner_session=owner,
                              owner_runtime=owner_runtime, native_role=native_role)
    return {"actorBinding": binding, "ownerMetadata": owner_metadata, "principal": principal}
