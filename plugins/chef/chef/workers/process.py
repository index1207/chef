"""Compatibility import for the shared bounded CLI process implementation."""

import sys

from chef.infrastructure import cli_process

# Imports and monkeypatches against the original path share the same engine.
sys.modules[__name__] = cli_process
