"""Check the OS boundary around verification artifacts when explicitly enabled."""

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

from chef.infrastructure.paths import inside_real_root, same_path
from chef.infrastructure.storage import make_private_directory
from chef.verification.contracts import VerificationError


def protection(settings):
    if not isinstance(settings, dict) or "evidenceProtection" not in settings:
        return False
    if settings["evidenceProtection"] != "os-owner":
        raise VerificationError('verify.evidenceProtection must be "os-owner"', "evidence_permissions")
    return True


def reject(message):
    raise VerificationError(message, "evidence_permissions")


def local_entry(path, directory):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        reject(f"verification storage requires a local path without links: {path}")
    if directory and not stat.S_ISDIR(info.st_mode):
        reject(f"verification storage requires a directory: {path}")
    if not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        reject(f"verification evidence must be a regular file with one link: {path}")
    return info


def posix_access(entries, owner, writing):
    uid = owner.stat().st_uid
    if writing and uid != os.geteuid():
        reject("only the mission state owner may publish verification evidence")
    for path, info, ancestor in entries:
        allowed = (uid, 0) if ancestor else (uid,)
        # A trusted sticky parent cannot remove the protected, owner-held child.
        sticky_parent = ancestor and info.st_mode & stat.S_ISVTX
        if info.st_uid not in allowed or (info.st_mode & 0o022 and not sticky_parent):
            reject(f"verification storage permits writes by another OS principal: {path}")
    if sys.platform == "darwin":
        paths = [str(path) for path, _, _ in entries]
        result = subprocess.run(["/bin/ls", "-lde", *paths], capture_output=True, timeout=10)
        if result.returncode or re.search(rb"^\s+\d+:.*\ballow\b", result.stdout, re.MULTILINE):
            reject("verification storage must use owner-only write permissions without extended allow ACLs")


def windows_access(entries, owner, writing):
    from chef.verification.windows_acl import Security

    system = Security()
    sid, _ = system.acl(owner)
    if writing and system.caller() != sid:
        reject("only the mission state owner may publish verification evidence")
    privileged = {sid, "S-1-5-18", "S-1-5-32-544", "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"}
    for path, _, ancestor in entries:
        entry_owner, rules = system.acl(path)
        if entry_owner not in (privileged if ancestor else {sid}):
            reject(f"unexpected verification storage owner: {path}")
        # Deletion, ACL changes and ownership changes can replace a protected child.
        ancestor_rights = 0x500D0040
        write_rights = ancestor_rights | 0x116
        for principal, mask, flags in rules:
            if ancestor and flags & 0x8:  # INHERIT_ONLY_ACE
                continue
            if principal == "S-1-3-4":  # OWNER RIGHTS represents the owner checked above.
                continue
            if principal not in privileged and mask & (ancestor_rights if ancestor else write_rights):
                reject(f"verification storage permits writes by another OS principal: {path}")


def check_access(owner, protected_paths, files=(), *, writing=False, ancestors=False):
    try:
        entries = [(path, local_entry(path, True), False) for path in protected_paths]
        if ancestors:
            entries.extend((path, local_entry(path, True), True) for path in owner.parents)
        entries.extend((path, local_entry(path, False), False) for path in files)
        check = windows_access if os.name == "nt" else posix_access
        check(entries, owner, writing)
    except (OSError, subprocess.TimeoutExpired) as error:
        reject(f"could not verify evidence permissions: {error}")


def directory(project, folder, settings, *, writing=False):
    mission = Path(os.path.abspath(folder))
    evidence = mission / "verification"
    if not protection(settings):
        if writing:
            evidence.mkdir(exist_ok=True)
        return evidence
    project = Path(project).resolve()
    state = mission.parent
    if same_path(project, state) or inside_real_root(project, state) or inside_real_root(state, project):
        reject("protected verification requires a dedicated paths.stateDir outside the workspace")
    check_access(state, (state, mission), writing=writing, ancestors=True)
    if writing:
        make_private_directory(evidence)
    check_access(state, (evidence,), writing=writing)
    return evidence


def files(evidence, *paths):
    checked = tuple(Path(path).absolute() for path in paths)
    if any(path.parent != evidence or path != Path(os.path.abspath(path)) for path in checked):
        reject("verification records and logs must be directly under the protected verification directory")
    check_access(evidence.parent.parent, (), checked)
