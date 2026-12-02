"""Health inspection and explicit repair without requiring slot configuration."""

import argparse
import json
import os

from chef.guards import adapters
from chef.health import service


def main(argv=None, runtime="claude"):
    parser = argparse.ArgumentParser(prog="chef health")
    parser.add_argument("--runtime", choices=("claude", "codex", "grok", "hermes"), default=runtime)
    parser.add_argument("--project")
    parser.add_argument("--repair", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    project = os.path.abspath(args.project or os.getcwd())
    try:
        try:
            located = adapters.find_adapter({"cwd": project, "han_runtime": args.runtime})
        except adapters.AdapterNotFound:
            if args.project:
                raise ValueError("selected project has no adapter")
            result = service.run(project, args.runtime, adapter={}, repair=args.repair)
            result["scope"] = "installation"
        else:
            result = service.run(located.project, args.runtime, repair=args.repair)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        result = {"schema": 1, "project": project, "runtime": args.runtime, "status": "conflict", "error": str(error)}
    print(json.dumps(service.public(result), ensure_ascii=False, indent=2))
    return 0 if result["status"] in ("healthy", "repaired") or (not args.repair and result["status"] == "stale") else 1
