#!/usr/bin/env python3
"""Source-checkout launcher for scopt helper-catalog."""

from pathlib import Path
import sys


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scopt.commands.helper_catalog import helper_catalog

    helper_catalog(prog_name=Path(__file__).name)
