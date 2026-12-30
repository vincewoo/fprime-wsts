#!/bin/bash
# The reference project of fprime-samd, F Prime's library for the Microchip SAMD21, at the commits given
# below, to test the toolkit on flight software that runs without an operating system (docs/samd.md). CI
# does (release-samd in tests/affected.py):
#
#   tests/release/samd.sh ../samd-reference
#   pip install -r ../samd-reference/lib/fprime/requirements.txt \
#       -r ../samd-reference/lib/fprime-samd/requirements.txt -e './python[mcp]' pytest
#
# in a virtual environment of its own; tests/e2e-samd/conftest.py says how to go on. The ARM compiler and
# the headers of the device are not fetched: a simulation needs neither.
set -euo pipefail

if [ $# -ne 1 ]; then
    echo "usage: $0 <new directory>" >&2
    exit 2
fi
if [ -e "$1" ]; then
    echo "$0: $1 exists" >&2
    exit 2
fi
# By commit, so that a change upstream does not fail a pull request: move them on now and then, all
# together, as the reference's submodules say
fetch() { # <repository> <directory> <commit>
    git init --quiet "$2"
    git -C "$2" fetch --quiet --depth 1 "https://github.com/$1" "$3"
    git -C "$2" -c advice.detachedHead=false checkout --quiet FETCH_HEAD
}
fetch fprime-community/fprime-samd-reference "$1" 9f8cb797b7b87e6014dc4e350d656e0861b3b2ce
fetch nasa/fprime "$1/lib/fprime" 9be2aac8506d6f4595da6616d333768392729378
fetch fprime-community/fprime-samd "$1/lib/fprime-samd" ab1580b3472a1409800229782ac029d999a0f6d9
fetch fprime-community/fprime-baremetal "$1/lib/fprime-baremetal" 3aca09300a364a86295b556110303f2c54bd594f
fetch fprime-community/fprime-devices "$1/lib/fprime-devices" dc15340424f5ad9f877d6208ccc79a7d50fbf8ea
# Its flight software, unchanged, plus one component that uses the drivers the reference has no use for:
# the analog to digital converter, SPI with a chip select, the reset and its cause
git -C "$1" apply "$(cd "$(dirname "$0")" && pwd)/samd-probe.patch"
echo "$1: the reference project of fprime-samd"
