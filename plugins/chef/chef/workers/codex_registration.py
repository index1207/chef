"""First-install Codex role registration that never overwrites user files."""

import os
import tempfile
import tomllib
from pathlib import Path

from chef.infrastructure import user_config
from chef.locations import PLUGIN_ROOT
from chef.workers import role_settings

RESTART = "Restart the Codex session so newly registered roles are loaded."


def agents_directory():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "agents"


def state(target):
    """Return missing, registered or a conflict reason; symlinks are never followed."""
    if target.is_symlink():
        return "conflict: symlink"
    if not os.path.lexists(target):
        return "missing"
    if not target.is_file():
        return "conflict: not a regular file"
    try:
        data = tomllib.loads(target.read_text(encoding="utf-8"))
        if (data.get("name") != "chef:" + target.stem.removeprefix("chef-")
                or not all(isinstance(data.get(key), str) and data[key].strip()
                           for key in ("description", "developer_instructions"))):
            return "conflict: unexpected or incomplete role definition"
    except (OSError, ValueError):
        return "conflict: unreadable role definition"
    return "registered"


def create_exclusive(target, text):
    """Write a temp file, then hard-link it into place; the link fails if target exists."""
    descriptor, name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(text.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _preferences():
    path = user_config.path()
    return path.read_bytes() if path.exists() else None


def register(render):
    """Add only missing Chef roles using effective global settings."""
    directory = agents_directory()
    result = {"directory": str(directory), "added": [], "existing": [], "conflicts": [],
              "reloadRequired": False, "instruction": RESTART}
    if directory.is_symlink() or (os.path.lexists(directory) and not directory.is_dir()):
        result["conflicts"].append({"path": str(directory), "reason": "agents directory must be a real directory"})
        return result
    role_settings.ensure_global()
    before = _preferences()
    prepared = role_settings.layers()
    aliases = {}
    for file in directory.glob("*.toml"):
        if file.is_symlink() or not file.is_file():
            continue
        try:
            alias = tomllib.loads(file.read_text(encoding="utf-8")).get("name")
        except (OSError, ValueError):
            continue
        if isinstance(alias, str):
            aliases.setdefault(alias, []).append(file)
    planned = []
    for role in role_settings.ROLES:
        name = "chef-" + role + ".toml"
        target = directory / name
        if any(path != target for path in aliases.get("chef:" + role, ())):
            result["conflicts"].append({"path": str(target), "reason": "role already defined in another file"})
            continue
        found = state(target)
        if found == "registered":
            result["existing"].append(str(target))
        elif found != "missing":
            result["conflicts"].append({"path": str(target), "reason": found[len("conflict: "):]})
        else:
            source = (PLUGIN_ROOT / "codex/agents" / name).read_text(encoding="utf-8")
            planned.append((target, render("codex", source, role_settings.resolve("codex", role, prepared=prepared))))
    if _preferences() != before:
        raise ValueError("global preferences changed during native role registration; retry")
    if planned:
        directory.mkdir(parents=True, exist_ok=True)
        if directory.is_symlink():
            raise ValueError("agents directory changed during registration: " + str(directory))
    for target, text in planned:
        try:
            create_exclusive(target, text)
        except FileExistsError:
            result["conflicts"].append({"path": str(target), "reason": "created concurrently; left untouched"})
            continue
        result["added"].append(str(target))
    result["reloadRequired"] = bool(result["added"])
    if result["existing"]:
        result["note"] = "Existing files were not modified; use sync-native to align their model fields."
    return result
