"""Compare two recorded executions of a proposed project check."""

from pathlib import Path

from chef.verification.contracts import RUNNER_VERSION, VerificationError, digest, read_json
from chef.verification.inspection import inspect_receipt_structure
from chef.verification.plan import project_path, step_inputs
from chef.verification.receipts import valid_receipt_evidence


def execution(path, check, status, exit_code):
    receipt = read_json(path)
    inspect_receipt_structure(receipt)
    if receipt.get("runnerVersion") != RUNNER_VERSION or receipt["status"] != status:
        raise VerificationError(f"expected a current-format {status} receipt for {check!r}")
    commands = receipt["plan"].get("commands", [])
    steps = receipt.get("steps", [])
    expected_step = "passed" if status == "pass" else "failed"
    if (len(commands) != 1 or commands[0].get("id") != check or len(steps) != 1
            or steps[0]["id"] != check or steps[0]["status"] != expected_step
            or type(steps[0].get("exitCode")) is not int or steps[0]["exitCode"] != exit_code):
        raise VerificationError(f"expected one fresh execution of {check!r} with exit code {exit_code}")
    if status == "fail" and receipt.get("failure", {}).get("category") != "command_exit":
        raise VerificationError("violation proof must show a deliberate check failure")
    if not all(receipt.get(field) for field in ("project", "mission", "unit", "runner")):
        raise VerificationError("check receipt is missing its project, mission, unit or runner")
    valid_receipt_evidence(receipt["project"], receipt["mission"], receipt["unit"], receipt)
    return receipt


def has_diagnostic(receipt, diagnostic):
    with Path(receipt["log"]).open(encoding="utf-8", errors="replace") as stream:
        return any(line.rstrip("\r\n") == diagnostic for line in stream)


def assess(normal_path, violation_path, check, fixture, violation_exit, diagnostic):
    if not 1 <= violation_exit <= 255 or not diagnostic.strip() or "\n" in diagnostic or "\r" in diagnostic:
        raise VerificationError("provide a positive violation exit code and one expected diagnostic line")
    normal = execution(normal_path, check, "pass", 0)
    violation = execution(violation_path, check, "fail", violation_exit)
    if any(normal[field] != violation[field] for field in ("project", "mission", "unit", "plan", "runner")):
        raise VerificationError("normal and violation runs must use the same unit, plan and tools")
    project = normal["project"]
    path = project_path(project, fixture).relative_to(Path(project).resolve()).as_posix()
    before, after = normal["snapshot"], violation["snapshot"]
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    command = normal["plan"]["commands"][0]
    if (changed != {path} or before.get(path) in (None, "missing") or after.get(path) in (None, "missing")
            or path not in step_inputs(project, command, before)):
        raise VerificationError("only the declared fixture file may change between runs")
    if (diagnostic == violation["error"] or has_diagnostic(normal, diagnostic)
            or not has_diagnostic(violation, diagnostic)):
        raise VerificationError("the expected diagnostic must occur only in the violation log")
    return {"check": check, "fixture": path, "diagnostic": diagnostic, "planSha256": digest(normal["plan"]),
            "normal": {"exitCode": 0, "receiptDigest": digest(normal)},
            "violation": {"exitCode": violation_exit, "receiptDigest": digest(violation)}}
