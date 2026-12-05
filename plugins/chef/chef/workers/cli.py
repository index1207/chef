"""Cross-runtime worker control shared by Claude, Codex and Grok."""

import argparse
import json
import sys

from chef.cli.input_json import stdin_object
from chef.guards.adapters import GuardOff
from chef.infrastructure.errors import UsageError
from chef.mission.contracts import StateError
from chef.verification.contracts import VerificationError

from chef.workers import controller
from chef.workers.store import Store
from chef.infrastructure.storage import atomic_write_json
from chef.mission import owner_commands

REQUEST_PREFLIGHT_API_VERSION = 1


def _public_status(value):
    """Return observational data without a credential or token-bearing path."""
    token = value.get("token")

    def clean(item):
        if isinstance(item, str) and isinstance(token, str) and token:
            return item.replace(token, "[redacted]")
        if isinstance(item, dict):
            return {clean(key): clean(detail) for key, detail in item.items()}
        if isinstance(item, list):
            return [clean(detail) for detail in item]
        return item

    return clean({key: item for key, item in value.items() if key != "token"})


def summary(value, store, *, expose_token=False, public_read=False):
    """Keep polling output small while preserving complete local evidence."""
    fields = ("key", "status", "native", "actualRole", "route", "created", "cancellationRequested",
              "cancelNative", "instruction", "reviewRecord")
    output = {name: value[name] for name in fields if name in value}
    if expose_token and "token" in value:
        output["token"] = value["token"]
    output["mode"] = value["request"].get("mode", "auto")
    output["explicitRolePreferences"] = value["request"].get("explicitRolePreferences", {})
    if value["request"].get("managedExecution"):
        output["execution"] = "supervised"
    output["allowedRuntimes"] = value["request"].get("allowedRuntimes", list(controller.RUNTIMES))
    if "allowedProfiles" in value["request"]:
        output["allowedProfiles"] = value["request"]["allowedProfiles"]
    if not public_read:
        output["details"] = str(controller.attempt_directory(store, value))
    if value.get("native") and value.get("status") in ("reserved", "running"):
        output["brief"] = value.get("brief", value["request"]["prompt"])
    result = value.get("result")
    if isinstance(result, dict):
        result_path = store.root / "details" / ("result-" + controller.digest(result) + ".json")
        if not result_path.exists():
            atomic_write_json(result_path, result, create_parents=True)
        output["details"] = str(result_path)
        compact = {name: result[name] for name in ("ok", "errorCode", "session_id", "exit_code") if name in result}
        truncated = False
        for name in ("result", "error"):
            text = result.get(name)
            if isinstance(text, str):
                compact[name] = text[:2000]
                truncated = truncated or len(text) > 2000
        for name in ("evidence", "files"):
            evidence = result.get(name)
            if isinstance(evidence, dict):
                compact[name] = dict(list(evidence.items())[:20])
                truncated = truncated or len(evidence) > 20
        compact["truncated"] = truncated
        if value["request"].get("reviewBinding") and result.get("ok") is True:
            compact["review"] = {"findingsCount": len(result["review"]["findings"]),
                                 "resolvedCount": len(result["review"]["resolvedIds"])}
        output["result"] = compact
    return output


def unit_options(parser):
    parser.add_argument("--role")
    parser.add_argument("--runtime", choices=controller.RUNTIMES)
    parser.add_argument("--session", help="current coordinator session ID")
    parser.add_argument("--request-id", help="stable ID for retrying this same dispatch")
    parser.add_argument("--project")
    parser.add_argument("--file", action="append", help="select an approved implementation file")
    parser.add_argument("--input-path", action="append", help="additional read-only input to fingerprint")
    parser.add_argument("--required-tool", action="append")
    parser.add_argument("--previous", help="prior job key for same-role follow-up work")
    parser.add_argument("--prompt", help="extra instructions specific to this worker")
    parser.add_argument("--review-kind", choices=("poc", "unit", "integration"))
    parser.add_argument("--receipt", help="review receipt, defaults to the latest successful verification")
    parser.add_argument("--mode", choices=controller.MODES, help="choose the eligible worker service")
    parser.add_argument("--profile", help="pin a registered account profile, or auto")
    parser.add_argument("--allowed-profile", action="append", help="restrict eligible registered accounts")
    parser.add_argument("--stage", choices=("initial", "followup", "escalated"), default=None)


class _StrictParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs["allow_abbrev"] = False
        kwargs["add_help"] = False
        super().__init__(*args, **kwargs)

    def error(self, message):
        raise ValueError("invalid worker command: " + message)


def argument_parser(*, strict=False):
    """Return the CLI grammar without opening worker state or running a job."""
    parser = (_StrictParser if strict else argparse.ArgumentParser)(description=__doc__)
    parser.add_argument("--home", help="private shared worker state directory")
    sub = parser.add_subparsers(dest="command", required=True)
    dispatch = sub.add_parser("dispatch", allow_abbrev=False)
    dispatch.add_argument("unit", nargs="?", help="dispatch from the saved unit brief and ACTIVE mission")
    dispatch.add_argument("--request", help="explicit request JSON file, or - for standard input")
    dispatch.add_argument("--stored-brief", action="store_true", help="reuse the approved unit brief")
    unit_options(dispatch)
    dispatch.add_argument("--host-role", action="append")
    dispatch.add_argument("--host-tool", action="append")
    run = sub.add_parser("run", allow_abbrev=False, help="dispatch and collect a supervised worker")
    run.add_argument("unit")
    unit_options(run)
    run.set_defaults(host_role=None, host_tool=None, stored_brief=False)
    run.add_argument("--record-review", action="store_true", help="record the completed bound review automatically")
    run.add_argument("--close-low", action="store_true", help="have reviewer-small check and close the current Low IDs")
    run.add_argument("--wait-seconds", type=int, default=0, help="wait for the result, 0 returns the dispatched key")
    for name in ("status", "wait", "cancel", "native-result", "recover-owner", "reconcile", "supervise"):
        command = sub.add_parser(name)
        command.add_argument("--key", required=True)
        command.add_argument("--details", action="store_true", help="include the complete stored request and result")
        if name not in ("status", "wait"):
            command.add_argument("--token", required=True)
        if name == "native-result":
            command.add_argument("--result", required=True, help="result JSON file, or - for standard input")
        if name == "wait":
            command.add_argument("--seconds", type=int, default=30)
        if name == "recover-owner":
            command.add_argument("--runtime", choices=controller.RUNTIMES, required=True)
            command.add_argument("--session", required=True)
        if name == "reconcile":
            command.add_argument("--evidence", action="append", required=True)
    return parser


def run_request(args):
    """Build the registered unit request, without health, admission or launch."""
    from chef.workers.unit_requests import build

    if args.command != "run":
        raise ValueError("expected the worker run operation")
    if not 0 <= args.wait_seconds <= 3600:
        raise ValueError("--wait-seconds must be 0..3600")
    request = build(args, managed=True)
    request["managedExecution"] = True
    if args.record_review or args.close_low:
        request["recordReview"] = True
    if args.close_low:
        request["closeLow"] = True
    for field, name in (("mode", "mode"), ("profile", "profile"),
                        ("allowed_profile", "allowedProfiles"), ("stage", "stage")):
        value = getattr(args, field)
        if value is not None:
            request[name] = value
    return request


def request_for_run(argv):
    """Strict, read-only command preflight shared with policy extensions."""
    args = argument_parser(strict=True).parse_args(argv)
    request = run_request(args)
    args.logical_role = controller.role_name(args.role)
    return args, request


def _dispatch_options(args, request):
    for field, name in (("mode", "mode"), ("profile", "profile"),
                        ("allowed_profile", "allowedProfiles"), ("stage", "stage")):
        value = getattr(args, field)
        if value is not None:
            request[name] = value
    return request


def dispatch_request(args):
    """Build a saved-unit dispatch request without admission or worker state."""
    from chef.workers.unit_requests import build

    if args.command != "dispatch" or not args.unit or args.request:
        raise ValueError("dispatch preflight requires a saved unit, without --request")
    return _dispatch_options(args, build(args))


def request_for_dispatch(argv):
    """Strict saved-unit preflight shared by the CLI and policy extensions."""
    args = argument_parser(strict=True).parse_args(argv)
    request = dispatch_request(args)
    args.logical_role = controller.role_name(args.role)
    return args, request


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    args = argument_parser().parse_args(argv)
    try:
        exit_code = 0
        if args.command == "run":
            request = run_request(args)
            _owner_operation(argv, request)
            store = Store(args.home)
            value = controller.dispatch(request, store=store)
            value = (controller.wait(value["key"], seconds=args.wait_seconds, store=store)
                     if args.wait_seconds else controller.status(value["key"], store=store))
            if value.get("reviewRecord", {}).get("status") == "interrupted":
                value = controller.finalize_review(store, value)
            if value["status"] in ("failed", "cancelled", "needs-inspection") or value.get(
                "reviewRecord", {}
            ).get("status") in ("blocked", "interrupted"):
                exit_code = 1
        elif args.command == "dispatch":
            if bool(args.unit) == bool(args.request):
                raise ValueError("supply a unit or --request, exactly one")
            if args.unit:
                request = dispatch_request(args)
            else:
                if any(getattr(args, field) is not None for field in (
                    "role", "runtime", "session", "request_id", "project", "file", "input_path",
                    "host_role", "host_tool", "required_tool", "previous", "prompt", "review_kind", "receipt",
                )):
                    raise ValueError("unit dispatch options cannot be combined with --request")
                request = stdin_object() if args.request == "-" else controller.read_json(args.request)
                if args.stored_brief:
                    request["useStoredBrief"] = True
                request = _dispatch_options(args, request)
            _owner_operation(argv, request)
            store = Store(args.home)
            value = controller.dispatch(request, store=store)
        else:
            store = Store(args.home)
            value = _existing_operation(args, store)
        read_only = args.command in ("status", "wait")
        if read_only:
            value = _public_status(value)
        if getattr(args, "details", False):
            report = value
        else:
            report = summary(value, store, expose_token=not read_only, public_read=read_only)
        print(json.dumps(report, ensure_ascii=False))
        return exit_code
    except (OSError, ValueError, RuntimeError, GuardOff, UsageError, StateError, VerificationError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return 1


def _owner_operation(argv, request):
    owner_commands.consume("worker", argv, project=request.get("project"), mission=request.get("mission"),
                           runtime=request.get("ownerRuntime"), session=request.get("ownerSession"))


def _existing_operation(args, store):
    if args.command == "status":
        return controller.status(args.key, store=store)
    if args.command == "cancel":
        return controller.cancel(args.key, args.token, store=store)
    if args.command == "wait":
        return controller.wait(args.key, seconds=args.seconds, store=store)
    if args.command == "recover-owner":
        return controller.recover_owner(args.key, args.token, args.runtime, args.session, store=store)
    if args.command == "reconcile":
        return controller.reconcile(args.key, args.token, args.evidence, store=store)
    if args.command == "native-result":
        result = stdin_object() if args.result == "-" else controller.read_json(args.result)
        return controller.native_result(args.key, args.token, result, store=store)
    return controller.supervise(args.key, args.token, store=store)
