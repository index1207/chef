"""Publish verified, content-addressed copies without changing an active selection."""

import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import sys
import tempfile

from chef.infrastructure.storage import atomic_write_json, make_private_directory


MANIFEST = ".chef-release.json"


class ReleaseError(ValueError):
    pass


def _bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _digest(value):
    return hashlib.sha256(_bytes(value)).hexdigest()


def _relative(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value or "\0" in value:
        raise ReleaseError("Release paths must be portable relative file names")
    path = PurePosixPath(value)
    if (not path.parts or path.is_absolute() or path.as_posix() != value
            or any(part in (".", "..") for part in path.parts)):
        raise ReleaseError("Release paths must be portable relative file names")
    if path.parts[0] == MANIFEST:
        raise ReleaseError("The release manifest name is reserved")
    return path


def _regular(path, root):
    for candidate in (path, *path.parents):
        info = candidate.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ReleaseError(f"Linked release inputs are unsupported: {candidate}")
        if candidate == root:
            break
    if not stat.S_ISREG(path.stat().st_mode):
        raise ReleaseError(f"Release input is not a regular file: {path}")


def _root(path):
    path = Path(path).absolute()
    if not path.is_dir() or path.resolve(strict=True) != path:
        raise ReleaseError(f"Release root must be an existing direct directory: {path}")
    if stat.S_ISLNK(path.lstat().st_mode) or getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
        raise ReleaseError(f"Linked release root is unsupported: {path}")
    return path


def _record(path, root):
    _regular(path, root)
    content = path.read_bytes()
    return {"sha256": hashlib.sha256(content).hexdigest(), "size": len(content),
            "executable": bool(path.stat().st_mode & stat.S_IXUSR)}


def _paths(root):
    files = []
    for path in root.rglob("*"):
        if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
            raise ReleaseError(f"Linked release inputs are unsupported: {path}")
        if path.is_file():
            files.append(path.relative_to(root).as_posix())
        elif not path.is_dir():
            raise ReleaseError(f"Release input is not a regular file: {path}")
    return sorted(files)


def _inventory(root, files):
    paths = _paths(root) if files is None else list(files)
    if not paths:
        raise ReleaseError("A release must contain at least one file")
    for path in paths:
        _relative(path)
    paths.sort()
    if len({path.casefold() for path in paths}) != len(paths):
        raise ReleaseError("Release file names collide")
    return {path: _record(root / Path(*_relative(path).parts), root) for path in paths}


def _manifest(value):
    if (not isinstance(value, dict) or set(value) != {"schema", "files"}
            or type(value.get("schema")) is not int or value["schema"] != 1):
        raise ReleaseError("Unsupported release manifest")
    files = value["files"]
    if not isinstance(files, dict) or not files:
        raise ReleaseError("Release manifest has no files")
    if len({name.casefold() for name in files}) != len(files):
        raise ReleaseError("Release file names collide")
    for name, record in files.items():
        _relative(name)
        if (not isinstance(record, dict) or set(record) != {"sha256", "size", "executable"}
                or not isinstance(record["sha256"], str) or len(record["sha256"]) != 64
                or any(char not in "0123456789abcdef" for char in record["sha256"])
                or type(record["size"]) is not int or record["size"] < 0
                or type(record["executable"]) is not bool):
            raise ReleaseError("Invalid release file record")
    return value


def plan_tree(source, releases_directory, *, files=None):
    """Read a source snapshot. No directories or active configuration are changed.

    ``files=None`` selects the complete tree; an explicit list selects only those
    files. Callers own exclusions and must keep generated files outside that list.
    """
    source = _root(source)
    parent = Path(releases_directory).absolute()
    if parent == source or parent.is_relative_to(source):
        raise ReleaseError("Release directory must be outside the source tree")
    if parent.resolve(strict=False) != parent:
        raise ReleaseError("Linked release destination is unsupported")
    manifest = {"schema": 1, "files": _inventory(source, files)}
    return {"schema": 1, "source": str(source), "releasesDirectory": str(parent),
            "completeTree": files is None, "releaseId": _digest(manifest), "manifest": manifest}


def verify(release, *, expected=None):
    """Verify the manifest, exact file set, directory set and all file contents."""
    release = _root(release)
    manifest_path = release / MANIFEST
    _regular(manifest_path, release)
    try:
        manifest = _manifest(json.loads(manifest_path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError) as error:
        raise ReleaseError("Cannot read a valid release manifest") from error
    if release.name != _digest(manifest) or (expected is not None and manifest != expected):
        raise ReleaseError("Release identity differs from its manifest")
    files = _paths(release)
    if set(files) != {*manifest["files"], MANIFEST}:
        raise ReleaseError("Release contains missing or unknown files")
    allowed_directories = {release}
    for name in manifest["files"]:
        allowed_directories.update((release / name).parents)
    for directory in release.rglob("*"):
        if directory.is_dir() and directory not in allowed_directories:
            raise ReleaseError("Release contains an unknown directory")
    if _inventory(release, manifest["files"]) != manifest["files"]:
        raise ReleaseError("Release file content or permissions changed")
    return {"schema": 1, "releaseId": release.name, "root": str(release), "manifest": manifest}


def _rename_new(source, destination):
    """Atomically rename without replacing even an empty unknown directory."""
    if os.name == "nt":
        os.rename(source, destination)  # Windows refuses an existing destination.
        return
    library = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith("linux") and hasattr(library, "renameat2"):
        result = library.renameat2(-100, os.fsencode(source), -100, os.fsencode(destination), 1)
    elif sys.platform == "darwin" and hasattr(library, "renamex_np"):
        result = library.renamex_np(os.fsencode(source), os.fsencode(destination), 4)
    else:
        raise ReleaseError("Atomic no-replace directory publication is unsupported on this platform")
    if result:
        number = ctypes.get_errno()
        if number in (errno.EEXIST, errno.ENOTEMPTY):
            raise FileExistsError(number, os.strerror(number), str(destination))
        raise OSError(number, os.strerror(number), str(destination))


def _sync_directory(path):
    if os.name != "nt":
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def publish(plan):
    """Publish once, or verify and reuse the identical existing release.

    Publication never edits source files, existing release files, or an active
    selection. A failed copy removes only its own uniquely named staging tree.
    """
    if not isinstance(plan, dict) or set(plan) != {
        "schema", "source", "releasesDirectory", "completeTree", "releaseId", "manifest"
    } or plan.get("schema") != 1 or type(plan["completeTree"]) is not bool:
        raise ReleaseError("Unsupported release plan")
    manifest = _manifest(plan["manifest"])
    if plan["releaseId"] != _digest(manifest):
        raise ReleaseError("Release plan identity changed")
    files = None if plan["completeTree"] else list(manifest["files"])
    current = plan_tree(plan["source"], plan["releasesDirectory"], files=files)
    if current != plan:
        raise ReleaseError("Release source changed since planning")
    parent = Path(plan["releasesDirectory"])
    make_private_directory(parent)
    parent = _root(parent)
    destination = parent / plan["releaseId"]
    if destination.exists() or destination.is_symlink():
        result = verify(destination, expected=manifest)
        result["created"] = False
        return result
    staging = Path(tempfile.mkdtemp(prefix=".release-", dir=parent))
    try:
        for name, record in manifest["files"].items():
            source = Path(plan["source"]) / name
            _regular(source, Path(plan["source"]))
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open("rb") as reader, target.open("xb") as writer:
                shutil.copyfileobj(reader, writer)
                writer.flush()
                os.fsync(writer.fileno())
            target.chmod(0o700 if record["executable"] else 0o600)
        atomic_write_json(staging / MANIFEST, manifest, durable=True)
        # Verify before publication, including inputs added to a complete tree.
        if plan_tree(plan["source"], parent, files=files) != plan:
            raise ReleaseError("Release source changed while copying")
        if _inventory(staging, manifest["files"]) != manifest["files"]:
            raise ReleaseError("Release copy does not match the planned source")
        for directory in sorted((path for path in staging.rglob("*") if path.is_dir()),
                                key=lambda path: len(path.parts), reverse=True):
            _sync_directory(directory)
        _sync_directory(staging)
        try:
            _rename_new(staging, destination)
        except FileExistsError:
            result = verify(destination, expected=manifest)
            result["created"] = False
            return result
        _sync_directory(parent)
        result = verify(destination, expected=manifest)
        result["created"] = True
        return result
    finally:
        if staging.exists():
            shutil.rmtree(staging)
