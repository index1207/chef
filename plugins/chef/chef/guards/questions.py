import ast
import os
import re

from chef.locations import PLUGIN_ROOT

STRUCTURED_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
PATCH_TOOLS = ("apply_patch", "ApplyPatch")
QUESTION_NAME = re.compile(r"(?:ask|confirm)-[^/]*\.md$", re.IGNORECASE)
PATCH_TARGET = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", re.MULTILINE)
SHELL_TOKEN = re.compile(r"""(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s<>]+)|(?:\d*>>?|\*>>?)""")
HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?[^\r\n]*\r?\n(.*?)\r?\n\1(?=\s|$)", re.DOTALL)
HERESTRING = re.compile(r"@['\"]\r?\n(.*?)\r?\n['\"]@", re.DOTALL)
PYTHON_NAME = re.compile(r"(?:python(?:\d+(?:\.\d+)*)?|py)(?:\.exe)?$", re.IGNORECASE)
COMMAND_SUBSTITUTION = re.compile(r"\$\(")
WRITE_MODES = frozenset("wax+")
PATH_METHODS = frozenset(("write_text", "write_bytes", "touch", "unlink", "rmdir", "mkdir"))
PATH_CONSTRUCTORS = frozenset(
    "pathlib." + name for name in ("Path", "PurePath", "PureWindowsPath", "PurePosixPath")
)
SHELL_WRITERS = frozenset(("set-content", "add-content", "out-file", "tee-object", "sc", "ac"))
SHELL_COPY = frozenset(("cp", "copy", "copy-item", "move", "mv", "move-item", "ren", "rename-item"))
SHELL_REMOVE = frozenset(("rm", "del", "erase", "remove-item", "rmdir", "rd", "touch", "mkdir"))
BUNDLED_CLI = str(PLUGIN_ROOT / "skills/mission/scripts/mission_state.py")
UNIFIED_CLI = str(PLUGIN_ROOT / "chef_cli.py")
QUESTION_ACTIONS = frozenset(("publish", "answer", "restore", "render"))


def absolute_path(path, cwd):
    return os.path.abspath(os.path.join(cwd, path))


def canonical_path(path):
    # Context identity must preserve distinct paths on case-sensitive volumes.
    # A conservative question-name match is a separate policy below.
    return os.path.normcase(os.path.normpath(os.path.realpath(path))).replace(os.sep, "/").rstrip("/")


def question_path(path):
    """Conservative question spelling match, never a project identity key."""
    return canonical_path(path).casefold()


def input_mapping(payload):
    value = payload.get("tool_input")
    return value if isinstance(value, dict) else {}


def resolved_payload(payload):
    if payload.get("han_runtime") == "grok":
        return payload
    tool_input = input_mapping(payload)
    tool_cwd = tool_input.get("cwd")
    if not isinstance(tool_cwd, str) or not tool_cwd:
        return payload
    return {
        **payload,
        "han_origin_cwd": payload.get("cwd") or os.getcwd(),
        "cwd": absolute_path(tool_cwd, payload.get("cwd") or os.getcwd()),
        "tool_input": {key: value for key, value in tool_input.items() if key != "cwd"},
    }


def adapter_contexts(payload, targets, guard):
    payload = resolved_payload(payload)
    runtime = payload.get("han_runtime", "claude")
    cwd = payload.get("cwd") or os.getcwd()
    starts = [cwd]
    if payload.get("han_origin_cwd"):
        starts.append(payload["han_origin_cwd"])
    if runtime == "claude" and os.environ.get("CLAUDE_PROJECT_DIR"):
        starts.append(os.environ["CLAUDE_PROJECT_DIR"])
    for target in targets:
        path = absolute_path(target, cwd)
        starts.extend((os.path.dirname(path), os.path.dirname(os.path.realpath(path))))
    found = {}
    pending = []
    errors = []
    for start in dict.fromkeys(starts):
        if runtime == "hermes":
            # Match native slot entry when a recorded registry no longer has an adapter.
            try:
                item = guard.locate_adapter({**payload, "cwd": start})
            except guard.GuardOff as error:
                errors.append(error)
                continue
            if item:
                found[(canonical_path(item.project), canonical_path(item.adapter_path))] = item
            continue
        chain = guard.ancestors(start)
        located = []
        for folder in chain:
            for relative in guard.adapter_relatives(runtime):
                path = os.path.join(folder, *relative)
                if os.path.isfile(path):
                    located.append(guard.Located(folder, path))
                    break
            if located:
                break
        if located:
            item = located[0]
            found[(canonical_path(item.project), canonical_path(item.adapter_path))] = item
        else:
            pending.append(chain)
    if pending:
        try:
            from chef.guards.slot_binding import discover_slot_binding, entry_matches

            seed = pending[0][0] if pending and pending[0] else None
            _, binding = discover_slot_binding(seed) if seed else ("", {})
            registry = (
                guard.Registry(os.path.abspath(binding["registry"]), "slotBinding")
                if binding
                else guard.resolve_registry(runtime, project=seed)
            )
            entries = guard.load_registry(registry.path) if registry.path and os.path.isdir(registry.path) else []
        except guard.GuardOff as error:
            errors.append(error)
            entries = []
        for chain in pending:
            for folder in chain:
                matches = [
                    entry
                    for entry in entries
                    if entry_matches(folder, entry, slot_name=os.path.basename(folder.rstrip(os.sep)))
                ]
                if matches:
                    item = guard.Located(
                        folder, os.path.join(registry.path, matches[0]["adapter"], "adapter.json")
                    )
                    found[(canonical_path(item.project), canonical_path(item.adapter_path))] = item
                    break
    contexts = []
    for located in found.values():
        try:
            contexts.append((located, guard.load_adapter(located.adapter_path, runtime=runtime)))
        except guard.GuardOff as error:
            errors.append(error)
    if not contexts and errors:
        raise errors[0]
    return contexts


def generated_history(folder, name):
    if not QUESTION_NAME.fullmatch(name):
        return False
    root = question_path(folder)
    sources = (
        (folder, name, root),
        (os.path.join(folder, "questions"), name[:-3] + ".json", root + "/questions"),
    )
    for directory, filename, expected in sources:
        if not os.path.isdir(directory) or question_path(directory) != expected:
            continue
        with os.scandir(directory) as entries:
            for entry in entries:
                if (
                    entry.name.casefold() == filename.casefold()
                    and entry.is_file()
                    and question_path(entry.path) == expected + "/" + filename.casefold()
                ):
                    return True
    return False


def mission_contexts(payload, targets, guard):
    try:
        contexts = adapter_contexts(payload, targets, guard)
    except guard.GuardOff:
        return []
    participating = []
    for located, adapter in contexts:
        try:
            active = guard.read_active(guard.state_dir_of(located.project, adapter))
        except Exception:
            continue
        if guard.participates_in_mission(active, payload):
            participating.append((located, adapter))
    return participating


def protected_path(target, cwd, contexts, guard):
    path = absolute_path(target, cwd)
    actual = os.path.normpath(os.path.realpath(path)).replace(os.sep, "/").rstrip("/")
    lexical = os.path.normpath(path).replace(os.sep, "/").rstrip("/")
    candidates = {(actual.casefold(), actual), (lexical.casefold(), lexical)}
    for located, adapter in contexts:
        state = guard.state_dir_of(located.project, adapter)
        actual_root = os.path.normpath(os.path.realpath(state)).replace(os.sep, "/").rstrip("/")
        lexical_root = os.path.normpath(os.path.abspath(state)).replace(os.sep, "/").rstrip("/")
        roots = {(actual_root.casefold(), actual_root), (lexical_root.casefold(), lexical_root)}
        for candidate, filesystem_path in candidates:
            for root, filesystem_root in roots:
                if not candidate.startswith(root + "/"):
                    continue
                parts = candidate[len(root) + 1 :].split("/")
                history = False
                if len(parts) == 4 and parts[1:3] == ["details", "history"]:
                    filesystem_parts = filesystem_path.split("/")[len(filesystem_root.split("/")) :]
                    history = generated_history(
                        os.path.join(filesystem_root, filesystem_parts[0]), filesystem_parts[3]
                    )
                if len(parts) >= 2 and (
                    parts[1] == "questions"
                    or (len(parts) == 2 and QUESTION_NAME.fullmatch(parts[1]))
                    or history
                ):
                    return True
    return False


def protected_tree(target, cwd, contexts, guard):
    filesystem_path = (
        os.path.normpath(os.path.realpath(absolute_path(target, cwd))).replace(os.sep, "/").rstrip("/")
    )
    path = filesystem_path.casefold()
    for located, adapter in contexts:
        state_dir = guard.state_dir_of(located.project, adapter)
        state = question_path(state_dir)
        if path.startswith(state + "/"):
            parts = path[len(state) + 1 :].split("/")
            if parts[1:] in (["details"], ["details", "history"]):
                filesystem_root = os.path.normpath(os.path.realpath(state_dir)).replace(os.sep, "/").rstrip("/")
                filesystem_parts = filesystem_path.split("/")[len(filesystem_root.split("/")) :]
                mission = os.path.join(filesystem_root, filesystem_parts[0])
                directory = filesystem_path
                if len(parts) == 2:
                    directory = os.path.join(filesystem_path, "history")
                if os.path.isdir(directory):
                    with os.scandir(directory) as histories:
                        if any(generated_history(mission, child.name) for child in histories):
                            return True
        ancestor = path == state or state.startswith(path + "/")
        mission_root = path.startswith(state + "/") and "/" not in path[len(state) + 1 :]
        if not ancestor and not mission_root:
            continue
        if not os.path.isdir(state_dir):
            continue
        with os.scandir(state_dir) as missions:
            for mission in missions:
                if not mission.is_dir():
                    continue
                mission_path = question_path(mission.path)
                if path != mission_path and not mission_path.startswith(path + "/"):
                    continue
                with os.scandir(mission.path) as children:
                    if any(
                        child.name.casefold() == "questions" or QUESTION_NAME.fullmatch(child.name)
                        for child in children
                    ):
                        return True
    return protected_path(target, cwd, contexts, guard)


def tool_targets(payload):
    tool_input = input_mapping(payload)
    if payload.get("tool_name") in STRUCTURED_TOOLS:
        return [
            value
            for key in ("file_path", "path", "notebook_path")
            if isinstance(value := tool_input.get(key), str) and value
        ]
    if payload.get("tool_name") in PATCH_TOOLS:
        if isinstance(payload.get("tool_input"), str):
            return PATCH_TARGET.findall(payload["tool_input"])
        for key in ("command", "patch", "input", "patch_text"):
            if isinstance(tool_input.get(key), str):
                return PATCH_TARGET.findall(tool_input[key])
    return []


def python_symbol(node, symbols):
    if isinstance(node, ast.Name):
        if node.id == "open":
            return symbols.get(node.id, "builtins.open")
        else:
            return symbols.get(node.id, "")
    if isinstance(node, ast.Attribute):
        base = python_symbol(node.value, symbols)
        if base:
            return base + "." + node.attr
    return ""


def path_receiver(node, path_names, symbols):
    if isinstance(node, ast.Name):
        return node.id in path_names
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return path_receiver(node.left, path_names, symbols)
    if isinstance(node, ast.Call):
        if python_symbol(node.func, symbols) in PATH_CONSTRUCTORS:
            return True
        if isinstance(node.func, ast.Attribute) and node.func.attr in (
            "resolve",
            "absolute",
            "expanduser",
            "joinpath",
        ):
            return path_receiver(node.func.value, path_names, symbols)
    return False


def constant_path(node, aliases, symbols):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return aliases.get(node.id, "")
    if isinstance(node, ast.BinOp):
        left, right = constant_path(node.left, aliases, symbols), constant_path(node.right, aliases, symbols)
        if left and right and isinstance(node.op, ast.Div):
            return os.path.join(left, right)
        if left and right and isinstance(node.op, ast.Add):
            return left + right
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name):
            name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            name = node.func.attr
        else:
            name = ""
        if (
            python_symbol(node.func, symbols) in PATH_CONSTRUCTORS
            or python_symbol(node.func, symbols) == "os.path.join"
        ):
            values = [constant_path(arg, aliases, symbols) for arg in node.args]
            if values and all(values):
                return os.path.join(*values)
            else:
                return ""
        if isinstance(node.func, ast.Attribute):
            base = constant_path(node.func.value, aliases, symbols)
            if base and name in ("resolve", "absolute", "expanduser"):
                return base
            if base and name == "joinpath":
                values = [constant_path(arg, aliases, symbols) for arg in node.args]
                if all(values):
                    return os.path.join(base, *values)
                else:
                    return ""
    return ""


def python_targets(source):
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return [], []
    aliases = {}
    symbols = {}
    path_names = set()
    targets = []
    subtrees = []
    for node in ordered_nodes(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                if item.asname:
                    symbols[item.asname] = item.name
                else:
                    symbols[item.name.split(".")[0]] = item.name.split(".")[0]
        if isinstance(node, ast.ImportFrom):
            for item in node.names:
                symbols[item.asname or item.name] = (node.module or "") + "." + item.name
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            if isinstance(node, ast.Assign):
                names = node.targets
            else:
                names = [node.target]
            value = constant_path(node.value, aliases, symbols)
            typed_path = path_receiver(node.value, path_names, symbols)
            symbol = python_symbol(node.value, symbols)
            for name in names:
                if isinstance(name, ast.Name):
                    aliases[name.id] = value
                    symbols[name.id] = symbol
                    path_names.discard(name.id)
                    if typed_path:
                        path_names.add(name.id)
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            name = node.func.attr
        else:
            name = ""
        receiver = ""
        if isinstance(node.func, ast.Attribute) and path_receiver(node.func.value, path_names, symbols):
            receiver = constant_path(node.func.value, aliases, symbols)
        callable_name = python_symbol(node.func, symbols)
        args = [constant_path(arg, aliases, symbols) for arg in node.args]
        keywords = {item.arg: constant_path(item.value, aliases, symbols) for item in node.keywords}
        owner, _, method = callable_name.rpartition(".")
        if owner in PATH_CONSTRUCTORS and node.args and path_receiver(node.args[0], path_names, symbols):
            receiver = args.pop(0)
            name = method
        if name in PATH_METHODS and receiver:
            targets.append(receiver)
            if name in ("unlink", "rmdir"):
                subtrees.append(receiver)
        elif (name == "open" and receiver) or callable_name in ("builtins.open", "io.open"):
            if receiver:
                path = receiver
                offset = 0
            else:
                if args:
                    path = args[0]
                else:
                    path = keywords.get("file", "")
                offset = 1
            if len(args) > offset:
                mode = args[offset]
            else:
                mode = keywords.get("mode", "r")
            if any(char in mode for char in WRITE_MODES):
                targets.append(path)
        elif (name in ("rename", "replace") and receiver) or callable_name in (
            "os.rename",
            "os.replace",
            "shutil.move",
        ):
            if receiver:
                paths = [receiver] + args[:1]
            else:
                paths = args[:2]
            targets.extend(paths)
            subtrees.extend(paths)
        elif callable_name in ("shutil.copy", "shutil.copy2", "shutil.copyfile", "shutil.copytree"):
            targets.extend(args[1:2])
        elif callable_name in (
            "os.remove",
            "os.unlink",
            "os.rmdir",
            "shutil.rmtree",
            "os.mkdir",
            "os.makedirs",
        ):
            targets.extend(args[:1])
            if name not in ("mkdir", "makedirs"):
                subtrees.extend(args[:1])
    return [target for target in targets if target], [target for target in subtrees if target]


def ordered_nodes(node):
    yield node
    for child in ast.iter_child_nodes(node):
        yield from ordered_nodes(child)


def positional_arguments(tokens):
    values = []
    skip = False
    for token in tokens:
        if skip:
            skip = False
        elif token.casefold() in ("-encoding", "-value", "-filter", "-include", "-exclude", "-width"):
            skip = True
        elif not token.startswith("-"):
            values.append(token)
    return values


def changed_directory(tokens, cwd):
    if not tokens or tokens[0].casefold() not in ("cd", "chdir", "set-location", "sl"):
        return cwd
    values = [token for token in tokens[1:] if not token.startswith("-") and token.casefold() != "/d"]
    if not values or any(char in values[0] for char in ("$", "`", "*", "?")):
        return cwd
    return absolute_path(values[0], cwd)


def ordered_fragments(command, tool_name, guard):
    variables = guard.Variables(fold_case=tool_name == "PowerShell")
    return guard.expand(guard.join_continuations(command, tool_name), tool_name, variables, 0)


def preceding_directory(command, tool_name, cwd, guard):
    for fragment in ordered_fragments(command, tool_name, guard):
        tokens = [guard.unquote(token) for token in SHELL_TOKEN.findall(fragment)]
        cwd = changed_directory(tokens, cwd)
    return cwd


def python_consumer(fragment, guard):
    tokens = [guard.unquote(token) for token in SHELL_TOKEN.findall(fragment)]
    return bool(tokens and PYTHON_NAME.fullmatch(re.split(r"[\\/]", tokens[0])[-1]))


def shell_targets(command, tool_name, cwd, guard):
    targets = []
    subtrees = []
    embedded = []

    def add_python(source, source_cwd):
        paths, trees = python_targets(source)
        targets.extend(absolute_path(path, source_cwd) for path in paths)
        subtrees.extend(absolute_path(path, source_cwd) for path in trees)

    def add_substitutions(source, source_cwd):
        bodies = guard.group_bodies(source, source, COMMAND_SUBSTITUTION)
        if tool_name != "PowerShell":
            bodies.extend(guard.BACKTICK_BODY.findall(source))
        for body in bodies:
            paths, trees = shell_targets(body, tool_name, source_cwd, guard)
            targets.extend(paths)
            subtrees.extend(trees)

    for match in HEREDOC.finditer(command):
        prefix = command[: match.start()]
        fragments = ordered_fragments(prefix, tool_name, guard)
        source_cwd = preceding_directory(prefix, tool_name, cwd, guard)
        if fragments and python_consumer(fragments[-1], guard):
            add_python(match.group(2), source_cwd)
        if not re.match(r"<<-?\s*['\"]", match.group(0)):
            add_substitutions(match.group(2), source_cwd)
        embedded.append(match.span(2))
    for match in HERESTRING.finditer(command):
        suffix = command[match.end() :].splitlines()[0] if command[match.end() :].splitlines() else ""
        source_cwd = preceding_directory(command[: match.start()], tool_name, cwd, guard)
        if suffix.lstrip().startswith("|") and python_consumer(suffix.lstrip()[1:].lstrip(), guard):
            add_python(match.group(1), source_cwd)
        if command[match.start() + 1] == '"':
            add_substitutions(match.group(1), source_cwd)
        embedded.append(match.span(1))
    for start, end in sorted(embedded, reverse=True):
        command = command[:start] + re.sub(r"[^\r\n]", " ", command[start:end]) + command[end:]
    for fragment in ordered_fragments(command, tool_name, guard):
        matches = list(SHELL_TOKEN.finditer(fragment))
        raw_tokens = [match[0] for match in matches]
        tokens = [guard.unquote(token) for token in raw_tokens]
        if not tokens:
            continue
        cwd = changed_directory(tokens, cwd)
        target_start, subtree_start = len(targets), len(subtrees)
        for index, token in enumerate(raw_tokens[:-1]):
            if re.fullmatch(r"(?:\d|\*)?>>?", token):
                successor = matches[index + 1]
                if matches[index].end() != successor.start() or not re.fullmatch(r"&[0-9]+", successor[0]):
                    targets.append(tokens[index + 1])
        executable = re.split(r"[\\/]", tokens[0])[-1].casefold()
        if PYTHON_NAME.fullmatch(executable) and "-c" in tokens:
            index = tokens.index("-c") + 1
            if index < len(tokens):
                add_python(tokens[index], cwd)
        if executable in SHELL_WRITERS:
            for flag in ("-path", "-literalpath", "-filepath"):
                folded = [token.casefold() for token in tokens]
                if flag in folded and folded.index(flag) + 1 < len(tokens):
                    targets.append(tokens[folded.index(flag) + 1])
                    break
            else:
                values = positional_arguments(tokens[1:])
                targets.extend(values[:1])
        elif executable in SHELL_COPY:
            folded = [token.casefold() for token in tokens]
            values = positional_arguments(tokens[1:])
            destinations = [
                tokens[folded.index(flag) + 1]
                for flag in ("-destination", "-newname", "-t", "--target-directory")
                if flag in folded and folded.index(flag) + 1 < len(tokens)
            ]
            destinations = destinations or values[-1:]
            sources = [
                tokens[folded.index(flag) + 1]
                for flag in ("-path", "-literalpath")
                if flag in folded and folded.index(flag) + 1 < len(tokens)
            ]
            sources = sources or [value for value in values if value not in destinations]
            for destination in destinations:
                if executable in ("ren", "rename-item"):
                    if os.path.basename(destination) == destination:
                        targets.extend(
                            os.path.join(os.path.dirname(absolute_path(source, cwd)), destination)
                            for source in sources
                        )
                elif os.path.isdir(absolute_path(destination, cwd)):
                    targets.extend(
                        os.path.join(destination, os.path.basename(source))
                        for source in sources
                    )
                else:
                    targets.append(destination)
            if executable in ("move", "mv", "move-item", "ren", "rename-item"):
                targets.extend(sources)
                subtrees.extend(sources)
        elif executable in SHELL_REMOVE:
            paths = [token for token in tokens[1:] if not token.startswith("-")]
            targets.extend(paths)
            if executable not in ("touch", "mkdir"):
                subtrees.extend(paths)
        elif executable in ("tee", "sed", "perl"):
            if executable == "tee" or any(token == "-i" or token.startswith("-i") for token in tokens[1:]):
                targets.extend(token for token in tokens[1:] if not token.startswith("-"))
        targets[target_start:] = [absolute_path(path, cwd) for path in targets[target_start:]]
        subtrees[subtree_start:] = [absolute_path(path, cwd) for path in subtrees[subtree_start:]]
    return targets, subtrees


def unbundled_question_commands(command, tool_name, cwd, guard):
    invocations = []
    for fragment in ordered_fragments(command, tool_name, guard):
        tokens = [guard.unquote(token) for token in SHELL_TOKEN.findall(fragment)]
        if not tokens:
            continue
        cwd = changed_directory(tokens, cwd)
        executable = re.split(r"[\\/]", tokens[0])[-1]
        candidates = tokens[1:] if PYTHON_NAME.fullmatch(executable) else tokens
        while candidates and candidates[0].startswith("-"):
            flag = candidates.pop(0)
            if flag in ("-c", "-m"):
                candidates = []
            elif flag in ("-X", "-W") and candidates:
                candidates.pop(0)
        if not candidates or re.split(r"[\\/]", candidates[0])[-1].casefold() not in (
            "mission_state.py", "chef_cli.py",
        ):
            continue
        script = absolute_path(candidates[0], cwd)
        if canonical_path(script) in (canonical_path(BUNDLED_CLI), canonical_path(UNIFIED_CLI)):
            continue
        if not any(
            tokens[index] == "question" and tokens[index + 1] in QUESTION_ACTIONS
            for index in range(len(tokens) - 1)
        ):
            continue
        project = cwd
        if "--project" in tokens and tokens.index("--project") + 1 < len(tokens):
            project = absolute_path(tokens[tokens.index("--project") + 1], cwd)
        invocations.append((os.path.join(project, "adapter-lookup"), script))
    return invocations


def question_write_reason(payload, guard):
    payload = resolved_payload(payload)
    if not isinstance(payload.get("session_id"), str) or not payload["session_id"]:
        return ""
    tool_name = payload.get("tool_name")
    targets = tool_targets(payload)
    contexts = mission_contexts(payload, targets, guard)
    if not contexts:
        return ""
    cwd = payload.get("cwd") or os.getcwd()
    unbundled = []
    subtrees = []
    if tool_name in guard.GUARDED_TOOLS:
        command = input_mapping(payload).get("command")
        if isinstance(command, str):
            paths, subtrees = shell_targets(command, tool_name, cwd, guard)
            targets.extend(paths)
            unbundled = unbundled_question_commands(command, tool_name, cwd, guard)
    if not targets and not unbundled:
        return ""
    contexts = mission_contexts(payload, targets + [project for project, _ in unbundled], guard)
    if unbundled and contexts:
        _, script = unbundled[0]
        return (
            f'질문 쓰기에 허용되지 않는 실행 경로: "{script}". '
            f'현재 번들의 "{BUNDLED_CLI}"로 question publish/answer/restore/render를 실행하세요.'
        )
    for target in targets:
        if protected_path(target, cwd, contexts, guard) or (
            target in subtrees and protected_tree(target, cwd, contexts, guard)
        ):
            return f"질문 정본·생성본은 직접 쓰지 않음: {target}. 번들 mission_state.py question publish/answer/restore/render 를 사용할 것"
    return ""
