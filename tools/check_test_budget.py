"""Enforce per-file length and collected-case limits. The line total is not checked."""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
SUFFIXES = {".py", ".json", ".tsv", ".txt"}
FILE_LIMIT = 400
CASE_LIMIT = 300
ABSOLUTE_CASE_LIMIT = 999


def line_count(path):
    return len(path.read_text(encoding="utf-8").splitlines())


def length_errors():
    errors = []
    for path in TESTS.rglob("*"):
        if not path.is_file() or path.suffix not in SUFFIXES or "__pycache__" in path.parts:
            continue
        count = line_count(path)
        if count > FILE_LIMIT:
            errors.append(f"{path.relative_to(ROOT)} has {count} lines; the limit is {FILE_LIMIT}")
    return errors


def case_errors():
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True,
    )
    text = completed.stdout + completed.stderr
    found = re.search(r"(\d+) tests collected", text)
    if not found:
        return [f"could not count collected tests\n{text[-800:]}"]
    count = int(found.group(1))
    if count > ABSOLUTE_CASE_LIMIT:
        return [f"{count} collected tests exceed the absolute limit {ABSOLUTE_CASE_LIMIT}"]
    if count > CASE_LIMIT:
        return [f"{count} collected tests exceed the limit {CASE_LIMIT}"]
    return []


def contract_errors():
    contracts = json.loads((TESTS / "fixtures/required_contracts.json").read_text(encoding="utf-8"))
    commands = json.loads((TESTS / "fixtures/guard_commands.json").read_text(encoding="utf-8"))
    errors = []
    if set(commands) != set(contracts["guardGroups"]):
        errors.append("guard_commands.json groups do not match required_contracts.json")
    for group in contracts["guardGroups"]:
        values = commands.get(group)
        if not isinstance(values, list) or not values:
            errors.append(f"guard group {group} is missing or empty")
    support = (TESTS / "support.py").read_text(encoding="utf-8")
    if "for name, commands in payload.items()" not in support:
        errors.append("each_guard_command must iterate every guard group")
    corpus = (TESTS / "integration/hooks/test_guard_corpus.py").read_text(encoding="utf-8")
    if "each_guard_command()" not in corpus:
        errors.append("the guard corpus test must run every listed command")
    install = (TESTS / "contracts/test_install.py").read_text(encoding="utf-8")
    if "install_paths.json" not in install and "INSTALL_PATHS" not in install:
        errors.append("the install test must run install_paths.json")
    sources = "\n".join(path.read_text(encoding="utf-8") for path in TESTS.rglob("test_*.py"))
    for kind in ("verificationInvalidations", "slotRefusals"):
        for item in contracts[kind]:
            if item not in sources:
                errors.append(f"{kind} item {item} is not referenced by a test")
    return errors


def main():
    errors = length_errors() + contract_errors() + case_errors()
    for error in errors:
        print(error)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
