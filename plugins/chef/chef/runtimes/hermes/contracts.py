"""Explicit, hash-bound read sources and project role definitions for native jobs."""

import hashlib
import copy
import os
import re
import stat
import tomllib
from contextlib import ExitStack
from pathlib import Path

from chef.guards import mission
from chef.infrastructure.configuration import read_adapter

SOURCE_LIMIT = 2 * 1024 * 1024


def native_routing(value):
    value = {} if value is None else value
    if not isinstance(value, dict) or set(value) - {"model", "provider"} or any(
            not isinstance(item, str) or not item.strip() or "\x00" in item for item in value.values()):
        raise ValueError("native role routing accepts nonempty model and provider strings only")
    return dict(value)


def settings_for(cwd):
    located = mission.locate_adapter({"cwd": str(cwd), "han_runtime": "hermes"})
    adapter = read_adapter(located.adapter_path, "hermes") if located else {}
    if adapter.get("taskContracts"):
        raise ValueError("Hermes task contracts require settings bound by chef_delegate to a registered unit")
    return adapter.get("workers", {})


def task_assignment(adapter, arguments, cwd, folder):
    """Bind native role policy to the same trusted unit contract as CLI workers."""
    if not adapter.get("taskContracts"):
        if any(key in arguments for key in ("unit", "files", "taskKind")):
            raise ValueError("Hermes task scope requires adapter.taskContracts")
        return None
    from chef.mission import unit_scope
    from chef.mission.contracts import StateError, UNIT_HEADER, UNIT_ID, UNITS_FILE
    from chef.mission.storage import read_table, require_unit
    from chef.roles import bindings, contracts

    unit = arguments.get("unit")
    if not isinstance(unit, str) or not UNIT_ID.fullmatch(unit):
        raise ValueError("Hermes task contracts require a registered unit")
    try:
        row = require_unit(read_table(Path(folder) / UNITS_FILE, UNIT_HEADER), unit)
    except StateError as error:
        raise ValueError(str(error)) from error
    role = arguments["role"].removeprefix("chef:")
    request = {"role": role, "files": arguments.get("files", [])}
    if "taskKind" in arguments:
        request["taskKind"] = arguments["taskKind"]
    scope = unit_scope.files(cwd, row["files"])
    if not scope:
        raise ValueError("Hermes task contracts require an approved unit with an exact file scope")
    requested = request["files"]
    if not isinstance(requested, list):
        raise ValueError("Hermes task files must be an array")
    approved = {os.path.normcase(os.path.normpath(path)): path for path in scope}
    selected_files = []
    for path in requested or scope:
        normalized = contracts.relative(path, "Hermes task files")
        approved_path = approved.get(os.path.normcase(os.path.normpath(normalized)))
        if approved_path is None:
            raise ValueError("Hermes task file is outside the approved unit scope: " + normalized)
        if approved_path not in selected_files:
            selected_files.append(approved_path)
    request["files"] = selected_files
    contracts.prepare_request(adapter, request, scope=scope)
    selected = bindings.request_adapter(adapter, request)
    settings = copy.deepcopy(selected.get("workers", {}))
    if not isinstance(settings, dict):
        raise ValueError("workers must be an object")
    definitions = settings.get("roleContracts", {})
    if not isinstance(definitions, dict):
        raise ValueError("workers.roleContracts must be an object")
    purpose = contracts.ROLE_PURPOSES[role]
    actual = selected.get("roles", {}).get(purpose, "chef:" + role)
    default_role = actual in (role, "chef:" + role)
    definition = definitions.get("chef:" + role if default_role else actual)
    if definition is None and not default_role:
        definition = definitions.get(actual.removeprefix("chef:"))
    if definition is None and not default_role:
        raise ValueError("Hermes native role contract is unavailable: " + actual)
    # Legacy logical keys may point at a different domain. A default Chef role
    # uses its native body unless its exact, namespaced alias was registered.
    settings["roleContracts"] = {role: copy.deepcopy(definition)} if definition is not None else {}
    settings["taskContract"] = copy.deepcopy(request.get("taskContract", {}))
    settings["taskScopeFiles"] = list(selected_files)
    settings["taskKind"] = request.get("taskKind")
    settings["actualRole"] = actual
    return {"settings": settings, "request": request, "actualRole": actual}


def native_requirements(request):
    """Advertise only native tools and operations this host actually exposes."""
    role = request["role"]
    tools = {"Read"}
    if role in ("dev-small", "dev-medium"):
        tools.update(("Write", "Edit", "Bash"))
    elif role == "verifier":
        tools.add("Bash")
    missing = sorted(set(request.get("requiredTools", [])) - tools)
    if missing:
        raise ValueError("Hermes native worker does not support required tools: " + ", ".join(missing))
    # Native read supports bounded text and directory listing, not the CLI
    # search/extension-query protocol. Do not advertise those capabilities.
    missing = sorted(set(request.get("requiredCapabilities", [])) - {"read.file"})
    if missing:
        raise ValueError("Hermes native worker does not support required capabilities: " + ", ".join(missing))


class ReadSources:
    def __init__(self, values=None):
        values = {} if values is None else values
        if not isinstance(values, dict) or len(values) > 512:
            raise ValueError("workers.readOnlySources must be a bounded path/hash object")
        self.files = {}
        for value, fingerprint in values.items():
            if (not isinstance(value, str) or not os.path.isabs(value) or "\x00" in value
                    or not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint)):
                raise ValueError("read-only sources need absolute paths and SHA-256 hashes")
            path = Path(value)
            if str(path) != os.path.normpath(value) or path.resolve(strict=True) != path:
                raise ValueError("read-only source paths must be canonical and cannot follow links")
            self.files[str(path)] = fingerprint

    def contains(self, value):
        return isinstance(value, (str, Path)) and str(value) in self.files

    def bytes(self, value):
        path = Path(value)
        expected = self.files.get(str(path))
        if expected is None:
            raise ValueError("this file is not an approved read-only source")
        if path.resolve(strict=True) != path:
            raise ValueError("read-only sources cannot follow links")
        with ExitStack() as stack:
            if os.name == "posix":
                flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                directory = os.open(path.anchor, flags)
                stack.callback(os.close, directory)
                for part in path.parts[1:-1]:
                    directory = os.open(part, flags, dir_fd=directory)
                    stack.callback(os.close, directory)
                fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                stream = stack.enter_context(os.fdopen(fd, "rb"))
            else:
                stream = stack.enter_context(path.open("rb"))
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("read-only sources must be regular text files")
            data = stream.read(SOURCE_LIMIT + 1)
        if len(data) > SOURCE_LIMIT or b"\x00" in data or hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("read-only source changed, is too large, or is not text: " + str(path))
        return data

    def read(self, value, offset=0, limit=64 * 1024):
        data = self.bytes(value)
        end = min(len(data), offset + limit)
        return {"text": data[offset:end].decode("utf-8-sig" if offset == 0 else "utf-8", "replace"),
                "truncated": end < len(data), "next_offset": end}

    def validate(self):
        for path in self.files:
            self.bytes(path)


def role_contract(settings, cwd, role, routing=None):
    """Read the actual generated definition; instructions never set launch policy implicitly."""
    routing = native_routing(routing)
    definitions = settings.get("roleContracts", {})
    if not isinstance(definitions, dict):
        raise ValueError("workers.roleContracts must be an object")
    contract = definitions.get(role, definitions.get("chef:" + role))
    if contract is None:
        return routing, ""
    if (not isinstance(contract, dict) or set(contract) != {"path", "sha256", "modelPolicy"}
            or contract["modelPolicy"] not in ("definition", "inherit")):
        raise ValueError("role contracts require path, sha256 and modelPolicy")
    relative = contract["path"]
    if (not isinstance(relative, str) or not relative or os.path.isabs(relative)
            or any(part in ("", ".", "..", ".git") for part in relative.split("/")) or "\\" in relative):
        raise ValueError("role instructions must use a workspace-relative path")
    root = Path(cwd).resolve(strict=True)
    path = root / relative
    if not path.resolve(strict=True).is_relative_to(root):
        raise ValueError("role instructions escaped the workspace")
    source = ReadSources({str(path): contract["sha256"]})
    definition = tomllib.loads(source.bytes(path).decode("utf-8-sig"))
    body = definition.get("developer_instructions")
    if not isinstance(body, str) or not body.strip() or len(body) > 24000:
        raise ValueError("role instructions must contain bounded developer_instructions")
    # The role's source format is Codex TOML, but reasoning effort belongs to
    # the Hermes host. Import only the model; do not turn Codex's effort into
    # a worker override or a readiness requirement.
    declared = {"model": definition["model"]} if "model" in definition else {}
    if contract["modelPolicy"] == "inherit" and declared:
        raise ValueError("an inherited role must not retain a fixed model setting")
    if "model" in declared:
        model = declared["model"]
        if not isinstance(model, str) or not model.strip() or "\x00" in model or ("model" in routing and routing["model"] != model):
            raise ValueError("Hermes routing conflicts with the fixed role model")
        routing["model"] = model
    return routing, body


def preflight(settings, cwd, roles):
    sources = ReadSources(settings.get("readOnlySources"))
    sources.validate()
    configured = settings.get("hermesRoles", {})
    if not isinstance(configured, dict):
        raise ValueError("workers.hermesRoles must be an object")
    for role in roles:
        try:
            role_contract(settings, cwd, role, configured.get(role, configured.get("chef:" + role)))
        except (OSError, ValueError) as error:
            raise ValueError(f"chef:{role}: {error}") from error
