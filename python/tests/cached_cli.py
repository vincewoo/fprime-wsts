"""`fprime-wsts` in a process of its own, with the FPP tools' answers kept as in the tests
(`fpp_cache.py`): for tests of what runs the command line, where only the first run need be
the real one"""

import sys

import fpp_cache
from fprime_wsts.cli import main

if __name__ == "__main__":
    fpp_cache.install()
    sys.exit(main())
