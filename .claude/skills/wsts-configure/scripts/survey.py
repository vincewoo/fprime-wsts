#!/usr/bin/env python3
"""Survey F´ projects, for configuring a simulation.

The survey itself is part of fprime-wsts (`fprime_wsts/survey.py`; `fprime-wsts survey` and
`fprime-wsts init` are the same code). This script adds the skill's defaults: it searches
the simulation project that pins the toolkit it is part of, or the siblings of a clone, and writes starter manifests with --starter-dir.

Usage:
  survey.py [DIR ...] [--deployment NAME]... [--no-trial] [--json]
            [--starter-dir DIR [--no-submodule] [--starter-models]]

A new simulation project written with --starter-dir gets the toolkit as a git submodule at
lib/fprime-wsts, as `fprime-wsts init` gives it.

Needs fprime-wsts installed (docs/getting-started/installation.md).
"""

import sys
from pathlib import Path

WSTS_ROOT = Path(__file__).resolve().parents[4]  # <toolkit>/.claude/skills/<skill>/scripts, links resolved

try:
    from fprime_wsts.survey import main
except ImportError as error:  # pragma: no cover - environment problem, reported plainly
    sys.exit(
        f"survey.py: cannot import fprime_wsts ({error}).\n"
        f"Activate the virtual environment where it is installed, or install it:\n"
        f"  pip install -e '{WSTS_ROOT}/python[fprime]'"
    )

if __name__ == "__main__":
    # The checkouts beside the toolkit, or the simulation project that pins it (lib/fprime-wsts)
    pinned = WSTS_ROOT.parent.name == "lib" and WSTS_ROOT.name == "fprime-wsts"
    sys.exit(main(default_dirs=[WSTS_ROOT.parents[1] if pinned else WSTS_ROOT.parent]))
