"""Read file paths from a unit brief without treating prose as write scope."""

import json
from pathlib import Path, PureWindowsPath

from chef.infrastructure.paths import inside_real_root


def _entry(root, entry):
    if not isinstance(entry, str) or not entry or entry != entry.strip():
        return None
    value = entry.replace("\\", "/")
    if (PureWindowsPath(value).anchor or any(char in value for char in '*?[]:"<>|')
            or any(ord(char) < 32 for char in value)
            or any(part in ("", ".", "..") for part in value.split("/"))):
        return None
    target = root / value
    if not inside_real_root(root, target) or target.resolve() != target:
        return None
    return value, target


def files(project, cell):
    if not isinstance(cell, str):
        return []
    root = Path(project).resolve()
    structured = cell.startswith("[")
    try:
        entries = json.loads(cell) if structured else _legacy_files(root, cell)
    except ValueError:
        return []
    if not isinstance(entries, list):
        return []
    result = []
    for entry in entries:
        checked = _entry(root, entry)
        if checked is None:
            return []
        value, target = checked
        if target.is_dir() or (not structured and not target.is_file()):
            return []
        result.append(value)
    return list(dict.fromkeys(result))


def _legacy_entries(cell):
    if cell != cell.strip() or any(ord(char) < 32 for char in cell):
        return []
    entries = [entry.strip(" ") for entry in cell.split(",")]
    return entries if all(entries) else []


def _legacy_files(root, cell):
    parts = _legacy_entries(cell)
    if len(parts) < 2:
        return [cell]
    whole = _entry(root, cell)
    if whole is not None and whole[1].is_file():
        # Preserve the previously valid single-file spelling. The writer can
        # select both interpretations explicitly via a JSON array.
        return [cell]
    return parts


def declared_scope(project, cell):
    """Read exact unit files or literal legacy file and directory declarations.

    File dispatch keeps using ``files``. Extensions validating an existing unit
    may preserve an explicit directory or clearly named creation target without
    guessing prose or globs. Ambiguous new names require a structured file list.
    """
    if not isinstance(cell, str):
        return []
    if cell.startswith("["):
        return [{"path": value, "kind": "file"} for value in files(project, cell)]
    root = Path(project).resolve()
    result = []
    exact = _entry(root, cell)
    entries = [cell] if exact is not None and exact[1].is_file() else _legacy_entries(cell)
    for entry in entries:
        explicit = entry.endswith(("/", "\\"))
        checked = _entry(root, entry[:-1] if explicit else entry)
        if checked is None:
            return []
        value, target = checked
        if not explicit and target.is_file():
            kind = "file"
        elif not target.is_file() and (explicit or target.is_dir()):
            kind = "directory"
        # Preserve a clearly named legacy creation target as one exact file,
        # never a prefix. Bare words or prose require a structured file list.
        elif (not explicit and not target.exists() and not any(char.isspace() for char in value)
                and ("/" in value or Path(value).suffix)):
            kind = "file"
        else:
            return []
        scope = {"path": value, "kind": kind}
        if scope not in result:
            result.append(scope)
    return result
