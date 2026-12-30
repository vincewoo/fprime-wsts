#!/bin/bash
# F Prime's reference project for Zephyr, at the commits given below, to test the toolkit on a
# microcontroller's flight software (docs/zephyr.md). CI does (release-zephyr in tests/affected.py):
#
#   tests/release/zephyr.sh ../zephyr-reference
#   pip install -r ../zephyr-reference/lib/fprime/requirements.txt -e './python[mcp]' pytest
#
# in a virtual environment of its own; tests/e2e-zephyr/conftest.py says how to go on. Zephyr itself
# (gigabytes, with its modules and toolchain) is not fetched: a simulation needs none of it.
set -euo pipefail

if [ $# -ne 1 ]; then
    echo "usage: $0 <new directory>" >&2
    exit 2
fi
if [ -e "$1" ]; then
    echo "$0: $1 exists" >&2
    exit 2
fi
# By commit, so that a change upstream does not fail a pull request: move them on now and then, the
# three together, as the reference's submodules say
fetch() { # <repository> <directory> <commit>
    git init --quiet "$2"
    git -C "$2" fetch --quiet --depth 1 "https://github.com/$1" "$3"
    git -C "$2" -c advice.detachedHead=false checkout --quiet FETCH_HEAD
}
fetch fprime-community/fprime-zephyr-reference "$1" 1d195c63b7f01cea135af24c03cd4bd3c0eb6868
fetch nasa/fprime "$1/lib/fprime" 6d76adb952ebc56b4c74e629dd9ac8cfa21b8e3b
fetch fprime-community/fprime-zephyr "$1/lib/fprime-zephyr" a421b9919341ebb5dbd88e26a9cf3c2571166363
echo "$1: F Prime's Zephyr reference"
