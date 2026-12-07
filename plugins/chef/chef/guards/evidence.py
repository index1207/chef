"""Keep direct tool writes out of the mission verification directory."""

import os
from pathlib import Path

from chef.guards import questions


def relative_evidence(target, root, guard):
    if not target.is_relative_to(root):
        return False
    parts = target.relative_to(root).parts
    return len(parts) > 1 and guard.valid_mission_id(parts[0]) and parts[1].casefold() == "verification"


def matched(target, state, subtree, guard):
    paths = {Path(os.path.abspath(target)), Path(os.path.realpath(target))}
    roots = {Path(os.path.abspath(state)), Path(os.path.realpath(state))}
    if any(relative_evidence(path, root, guard) for path in paths for root in roots):
        return True
    if not subtree:
        return False
    for path in paths:
        for root in roots:
            if root.is_relative_to(path) or path.parent == root:
                if any(artifact.resolve().is_relative_to(path) or artifact.is_relative_to(path)
                       for artifact in root.glob("*/verification") if guard.valid_mission_id(artifact.parent.name)):
                    return True
    return False


def write_reason(payload, guard):
    targets = questions.tool_targets(payload)
    tool = payload.get("tool_name")
    cwd = payload.get("cwd") or os.getcwd()
    subtrees = []
    if tool in guard.GUARDED_TOOLS:
        command = questions.input_mapping(payload).get("command")
        if isinstance(command, str) and len(command) <= 128 * 1024:
            paths, subtrees = questions.shell_targets(command, tool, cwd, guard)
            targets.extend(paths)
    if not targets and not subtrees:
        return ""
    contexts = questions.adapter_contexts(payload, [*targets, *subtrees], guard)
    for located, adapter in contexts:
        state = guard.state_dir_of(located.project, adapter)
        for target in {*targets, *subtrees}:
            path = questions.absolute_path(target, cwd)
            if matched(path, state, target in subtrees, guard):
                return "Chef verification files are written by the bundled verification and review commands"
    return ""
