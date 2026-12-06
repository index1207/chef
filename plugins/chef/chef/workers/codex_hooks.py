"""Read the effective native hook inventory before exposing Codex structured writes."""

import json
import os
from pathlib import Path
import re

from chef.infrastructure.fingerprints import execution_digest
from chef.infrastructure.paths import same_path
from chef.locations import PLUGIN_ROOT
from chef.workers import process


WRITES = frozenset(("Write", "Edit", "MultiEdit", "NotebookEdit", "apply_patch", "ApplyPatch"))


def messages(raw):
    for line in raw.splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            yield value


def inventory(executable, cwd, env, overrides, *, enable_hooks=True):
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"clientInfo": {"name": "chef-worker", "version": "1"},
                    "capabilities": {"experimentalApi": True}}},
        {"jsonrpc": "2.0", "method": "initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "hooks/list", "params": {"cwds": [cwd]}},
    ]
    features = ["--enable", "hooks"] if enable_hooks else []
    result = process.run([executable, "--no-daemon", "app-server", "--stdio", *features,
                          "--disable", "multi_agent", *overrides],
                         "\n".join(json.dumps(row) for row in requests) + "\n", cwd=cwd, env=env, timeout=20,
                         complete=lambda output: any(row.get("id") == 2 for row in messages(output)))
    replies = [row["result"] for row in messages(result.stdout) if row.get("id") == 2 and "result" in row]
    if len(replies) != 1 or not isinstance(replies[0], dict) or not isinstance(replies[0].get("data"), list):
        raise ValueError("Codex did not report effective native hooks for its writer workspace")
    rows = [row for row in replies[0]["data"] if isinstance(row, dict)
            and isinstance(row.get("cwd"), str) and same_path(row["cwd"], cwd)]
    if len(rows) != 1 or not isinstance(rows[0].get("hooks"), list):
        raise ValueError("Codex native hook inventory did not identify the writer workspace")
    return rows[0]["hooks"]


def comparable(command):
    return command.replace("\\", "/").casefold() if os.name == "nt" else command


def require_writer_hooks(rows, *, root=PLUGIN_ROOT):
    """Check exact loaded definitions and trusted commands, not persisted trust internals."""
    root = Path(root)
    manifest_path = root / "codex/hooks.json"
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    required = {"sessionStart": {"startup", "resume"}, "preToolUse": WRITES}
    covered = {}
    verifying = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("eventName") not in required:
            continue
        event = row["eventName"]
        if (row.get("source") != "plugin" or row.get("handlerType") != "command"
                or row.get("enabled") is not True or row.get("trustStatus") != "trusted"
                or not isinstance(row.get("currentHash"), str) or not row["currentHash"]
                or not isinstance(row.get("sourcePath"), str) or not isinstance(row.get("command"), str)):
            continue
        candidate_manifest = Path(row["sourcePath"])
        if not candidate_manifest.is_absolute() or candidate_manifest.name != "hooks.json" or candidate_manifest.parent.name != "codex":
            continue
        source = candidate_manifest.parent.parent
        if source not in verifying:
            files = ("codex/session_rules.py", "codex/mission_guard.py", "hooks/run-python.sh")
            try:
                verifying[source] = (candidate_manifest.read_bytes() == manifest_bytes
                                     and all((source / name).read_bytes() == (root / name).read_bytes() for name in files)
                                     and execution_digest(source / "chef") == execution_digest(root / "chef"))
            except OSError:
                verifying[source] = False
        if not verifying[source]:
            continue
        target = "codex/session_rules.py" if event == "sessionStart" else "codex/mission_guard.py"
        key = event[0].upper() + event[1:]
        for group in manifest["hooks"].get(key, []):
            matcher = group.get("matcher")
            if not isinstance(matcher, str) or matcher != row.get("matcher"):
                continue
            for hook in group["hooks"]:
                command = hook.get("commandWindows" if os.name == "nt" else "command") or hook["command"]
                if target not in command:
                    continue
                expanded = command.replace("${PLUGIN_ROOT}", str(source))
                if comparable(row["command"]) in (comparable(command), comparable(expanded)):
                    by_event = covered.setdefault(source, {})
                    by_event.setdefault(event, set()).update(
                        item for item in required[event] if re.fullmatch(matcher, item))
    if not any(all(required[event].issubset(events.get(event, ())) for event in required)
               for events in covered.values()):
        raise ValueError("Codex structured writer needs trusted Chef PreToolUse and SessionStart hooks from the same current installation")
