"""Apply adapter requirements and select trusted, scoped task role contracts."""

import copy
import fnmatch
import os
import re


ROLE_KEYS = {"research", "implement", "implementSmall", "verify", "review", "reviewSmall", "audit"}
ROLE_PURPOSES = {"researcher": "research", "dev-medium": "implement", "dev-small": "implementSmall",
                 "verifier": "verify", "code-reviewer": "review", "reviewer-small": "reviewSmall"}
CONTRACT_FIELDS = {"roles", "allowedPaths", "excludedPaths", "readOnlySources", "requiredTools", "requiredCapabilities", "verifyGrades"}
REQUIREMENT_FIELDS = {"verifyGrades", "workerCapabilities"}
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]*\Z")
HASH = re.compile(r"[a-f0-9]{64}\Z")


def strings(value, label):
    if not isinstance(value, list) or any(not isinstance(item, str) or not NAME.fullmatch(item) for item in value):
        raise ValueError(label + " must be an array of nonempty identifiers")
    if len(value) != len(set(value)):
        raise ValueError(label + " must not contain duplicates")
    return list(value)


def requirement(value, label="requirements"):
    if not isinstance(value, dict) or set(value) - REQUIREMENT_FIELDS:
        raise ValueError(label + " supports verifyGrades and workerCapabilities only")
    return {key: strings(items, label + "." + key) for key, items in value.items()}


def combine_requirements(values):
    result = {}
    for value in values:
        for key, items in requirement(value).items():
            result[key] = list(dict.fromkeys([*result.get(key, []), *items]))
    return result


def relative(value, label):
    separators = tuple(separator for separator in (os.path.sep, os.path.altsep) if separator)
    if (not isinstance(value, str) or not value or "\x00" in value or ":" in value
            or value.startswith(separators)):
        raise ValueError(label + " must be a project-relative path")
    normalized = value
    for separator in separators:
        normalized = normalized.replace(separator, "/")
    parts = normalized.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(label + " cannot contain empty, dot or parent components")
    return "/".join(parts)


def path_matches(name, pattern):
    """Match path components; only ** may cross directory boundaries."""
    names = [os.path.normcase(part) for part in name.split("/")]
    patterns = [os.path.normcase(part) for part in pattern.split("/")]

    def match(left, right):
        if not right:
            return not left
        if right[0] == "**":
            return any(match(left[index:], right[1:]) for index in range(len(left) + 1))
        return bool(left) and fnmatch.fnmatchcase(left[0], right[0]) and match(left[1:], right[1:])

    return match(names, patterns)


def contains_path(contract, path):
    return (any(path_matches(path, pattern) for pattern in contract["allowedPaths"])
            and not any(path_matches(path, pattern) for pattern in contract.get("excludedPaths", [])))


def task_contracts(adapter):
    declared = adapter.get("taskContracts", {})
    if not isinstance(declared, dict):
        raise ValueError("taskContracts must be an object")
    result = {}
    for name, raw in declared.items():
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError("taskContracts names must be nonempty identifiers")
        if not isinstance(raw, dict) or set(raw) - CONTRACT_FIELDS:
            raise ValueError("taskContracts." + name + " has unsupported fields")
        contract = copy.deepcopy(raw)
        roles = contract.get("roles", {})
        if (not isinstance(roles, dict) or set(roles) - ROLE_KEYS
                or any(not isinstance(role, str) or not NAME.fullmatch(role) for role in roles.values())):
            raise ValueError("taskContracts." + name + ".roles must map role purposes to role names")
        paths = contract.get("allowedPaths", [])
        if not isinstance(paths, list) or not paths:
            raise ValueError("taskContracts." + name + ".allowedPaths must be a nonempty array")
        contract["allowedPaths"] = [relative(path, "task contract allowedPaths") for path in paths]
        if "excludedPaths" in contract:
            excluded = contract["excludedPaths"]
            if not isinstance(excluded, list):
                raise ValueError("taskContracts." + name + ".excludedPaths must be an array")
            contract["excludedPaths"] = [relative(path, "task contract excludedPaths") for path in excluded]
        sources = contract.get("readOnlySources", {})
        if (not isinstance(sources, dict)
                or any(not isinstance(path, str) or not os.path.isabs(path) or "\x00" in path
                       or not isinstance(digest, str) or not HASH.fullmatch(digest)
                       for path, digest in sources.items())):
            raise ValueError("task contract readOnlySources must map absolute files to SHA-256")
        for key in ("requiredTools", "requiredCapabilities", "verifyGrades"):
            if key in contract:
                strings(contract[key], "taskContracts." + name + "." + key)
        result[name] = contract
    return result


def apply_requirements(adapter, requirements=None):
    """Complete required grade membership after all adapter overlays.

    Callers composing several files may supply their collected requirements so
    a later array replacement cannot silently erase an earlier requirement.
    Unrelated verification settings and optional grades are preserved.
    """
    contracts = task_contracts(adapter)
    combined = combine_requirements([adapter.get("requirements", {}), *(requirements or [])])
    required = list(dict.fromkeys([*combined.get("verifyGrades", []),
                                  *(grade for contract in contracts.values() for grade in contract.get("verifyGrades", []))]))
    result = copy.deepcopy(adapter)
    if "requirements" in adapter or combined:
        result["requirements"] = combined
    if required:
        verify = result.setdefault("verify", {})
        if not isinstance(verify, dict):
            raise ValueError("verify must be an object when verification grades are required")
        grades = verify.get("grades", [])
        if not isinstance(grades, list) or any(not isinstance(grade, str) or not grade for grade in grades):
            raise ValueError("verify.grades must be an array of nonempty strings")
        verify["grades"] = [*grades, *(grade for grade in required if grade not in grades)]
    return result


def selected_contract(adapter, request):
    contracts = task_contracts(adapter)
    selected = request.get("taskKind")
    if selected is not None:
        if not isinstance(selected, str) or selected not in contracts:
            raise ValueError("taskKind is not declared in adapter.taskContracts")
        contract = contracts[selected]
        files = request.get("files", [])
        if not isinstance(files, list):
            raise ValueError("worker files must be an array")
        for path in files:
            normalized = relative(path, "worker files")
            if not contains_path(contract, normalized):
                raise ValueError("worker file is outside the selected task contract: " + normalized)
        return selected, contract
    if not contracts:
        return None, {}
    files = request.get("files", [])
    if not files:
        return None, {}
    if not isinstance(files, list):
        raise ValueError("worker files must be an array")
    names = [relative(path, "worker files") for path in files]
    matches = [(name, contract) for name, contract in contracts.items()
               if all(contains_path(contract, path) for path in names)]
    if len(matches) > 1:
        raise ValueError("worker files match multiple taskContracts; specify taskKind")
    if not matches:
        raise ValueError("worker files do not fit one declared task contract; split the assignment or declare its scope")
    return matches[0]


def task_roles(adapter, request):
    _, contract = selected_contract(adapter, request)
    return {**adapter.get("roles", {}), **contract.get("roles", {})}


def request_adapter(adapter, request):
    """Select trusted role/reference values, never request-provided policy."""
    _, contract = selected_contract(adapter, request)
    if not contract:
        return adapter
    result = {**adapter, "roles": task_roles(adapter, request)}
    if contract.get("readOnlySources"):
        workers = dict(adapter.get("workers", {}))
        sources = dict(workers.get("readOnlySources", {}))
        for path, digest in contract["readOnlySources"].items():
            if path in sources and sources[path] != digest:
                raise ValueError("task contract readOnlySources conflicts with workers.readOnlySources")
            sources[path] = digest
        result["workers"] = {**workers, "readOnlySources": sources}
    return result


def prepare_request(adapter, request, *, scope=None):
    """Bind a worker request to its adapter-declared task scope and capabilities."""
    if scope is not None and not isinstance(scope, list):
        raise ValueError("trusted task scope must be an array of project-relative paths")
    assignment_paths = request.get("files", []) or scope or []
    selection = {**request, "files": assignment_paths}
    if scope and adapter.get("taskContracts"):
        trusted_kind, _ = selected_contract(adapter, {**request, "files": scope})
        selection["taskKind"] = trusted_kind
    name, contract = selected_contract(adapter, selection)
    request.pop("taskContract", None)
    if contract:
        request["taskKind"] = name
        request["taskContract"] = copy.deepcopy(contract)
        if not isinstance(assignment_paths, list):
            raise ValueError("worker files must be an array")
        for path in assignment_paths:
            normalized = relative(path, "worker files")
            if not contains_path(contract, normalized):
                raise ValueError("worker file is outside the selected task contract: " + normalized)
        purpose = ROLE_PURPOSES.get(request.get("role", "").removeprefix("chef:"))
        roles = task_roles(adapter, request)
        expected = {roles.get(purpose, "chef:" + request.get("role", "").removeprefix("chef:"))}
        # The controller retains the original audit purpose and checks its
        # exact role; its normalized capability here is code-reviewer.
        if purpose == "review" and "audit" in roles:
            expected.add(roles["audit"])
        if "actualRole" in request and request["actualRole"] not in expected:
            raise ValueError("actualRole cannot override the selected task contract")
    requirements = requirement(adapter.get("requirements", {}))
    for field, required in (("requiredTools", contract.get("requiredTools", [])),
                            ("requiredCapabilities", [*requirements.get("workerCapabilities", []),
                                                       *contract.get("requiredCapabilities", [])])):
        if field in request or required:
            request[field] = list(dict.fromkeys([*strings(request.get(field, []), field), *required]))
