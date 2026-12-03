"""Static shell effects for core hooks and optional project policies."""

from dataclasses import dataclass
import re

from chef.guards import questions, shell
from chef.guards.commands import classify_p4, control_invocation, single_command_tokens
from chef.guards.p4 import p4_invocation, p4c_as_p4


@dataclass(frozen=True)
class ShellEffects:
    scopes: tuple[tuple[str, ...], ...] | None
    fragments: tuple[str, ...]
    writes: tuple[str, ...]
    subtrees: tuple[str, ...]
    explicit_paths: tuple[str, ...]
    perforce: bool
    perforce_changes: bool
    control: bool


def _literal_stages(command, tool):
    # Preserve positions while finding pipes outside quoted arguments. The
    # literal parser validates every stage before it can grant any scope.
    masked = re.sub(shell.QUOTED_TEXT, lambda match: ' ' * len(match[0]), command)
    stages, start = [], 0
    ends = [match.start() for match in re.finditer(r'\|', masked)]
    for end in (*ends, len(command)):
        stage = command[start:end].strip()
        if end != len(command):
            stage = re.sub(r'\s+2>&1$', '', stage)
        try:
            stages.append(tuple(single_command_tokens(stage, tool)))
        except ValueError:
            return None
        start = end + 1
    return tuple(stages)


def _explicit_paths(stages):
    for stage in stages or ():
        for arg in stage[1:]:
            for field in arg.split(';') if '=' in arg else (arg,):
                if '=' in field:
                    field = field.rsplit('=', 1)[1]
                if not field.startswith('-') and ('/' in field or '\\' in field):
                    yield field


def mutation_paths(command, tool, cwd):
    """Resolve supported explicit shell writes. Executable internals are opaque."""
    return questions.shell_targets(command, tool, str(cwd), shell)


def analyze_shell(command, tool, cwd):
    """Report evidence only. Project-specific authority is a caller decision."""
    scopes = _literal_stages(command, tool)
    fragments = shell.command_fragments(command, tool)
    writes, subtrees = mutation_paths(command, tool, cwd)
    p4 = [invocation for item in fragments if (invocation := p4_invocation(p4c_as_p4(item) or item))]
    return ShellEffects(scopes, tuple(fragments), tuple(dict.fromkeys(writes)),
                        tuple(dict.fromkeys(subtrees)), tuple(dict.fromkeys(_explicit_paths(scopes))),
                        bool(p4), any(classify_p4(verb, args) != "read" for _, verb, args in p4),
                        bool(control_invocation(command, tool)))
