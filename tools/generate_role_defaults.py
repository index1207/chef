"""Generate baseline native headers from the first-install template, never user preferences."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins/chef"))

from chef.workers import backends, role_settings
from chef.workers.config_cli import render


def generate(write=False):
    defaults = [(str(role_settings.template_path()), role_settings.initial_config()["workers"])]
    mismatches = []
    for runtime in role_settings.RUNTIMES:
        for role in role_settings.ROLES:
            path, _ = backends.definition_path(runtime, role, {})
            source = path.read_text(encoding="utf-8")
            config = role_settings.resolve(runtime, role, prepared=defaults)
            expected = render(runtime, source, config)
            if expected != source:
                mismatches.append(str(path.relative_to(ROOT)))
                if write:
                    path.write_text(expected, encoding="utf-8", newline="\n")
    return mismatches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    mismatches = generate(args.write)
    for path in mismatches:
        print(path)
    return 0 if args.write or not mismatches else 1


if __name__ == "__main__":
    raise SystemExit(main())
