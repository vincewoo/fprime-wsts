#!/bin/bash
# A copy of this checkout on another F Prime release than the one it pins, to test that the
# toolkit supports flight projects of that release (CI does, for v4.3.0, v4.2.0 and v4.1.1), or of
# F Prime's development branch, on the way to its next release, at the commits given below:
#
#   tests/release/prepare.sh v4.3.0 ../wsts-v4.3
#   tests/release/prepare.sh devel ../wsts-devel
#
# The copy has the files git tracks, as they are now, lib/fprime and lib/fprime-vxworks at the
# release's tag, and the examples' flight projects as they would be written for the release.
# Install the tools that release pins in a virtual environment of their own, and in the copy
# generate, build and test the examples as usual:
#
#   pip install -r lib/fprime/requirements.txt -e './python[mcp]' pytest
#   fprime-wsts generate examples/mission-sim/wsts-system.yaml
#
# The examples are written in FPP that v4.2 and before do not have (topology ports, `system`). Their
# copy has the framework's own Ref deployment at examples/ref instead: tests/e2e-ref/conftest.py
# says how to simulate and test it.
set -euo pipefail

if [ $# -ne 2 ]; then
    echo "usage: $0 <F Prime release tag, e.g. v4.3.0, or devel> <new directory>" >&2
    exit 2
fi
release=$1
copy=$2
# What `devel` is here. Named by commit so that a change upstream does not fail a pull request: move
# them on now and then
devel_fprime=ea3fc9362f008c31cad5bc398034f5c789ef207c
devel_vxworks=57fe0d8c2e8a08309272f5ec610836406c6c2762
here=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)

case $release in
    v4.3.* | devel) ref= ;;
    v4.[12].*) ref=1 ;;
    *) echo "$0: only v4.1 to v4.3 and devel are known; add what the examples need on $release here" >&2; exit 2 ;;
esac
if [ -e "$copy" ]; then
    echo "$0: $copy exists" >&2
    exit 2
fi
if [ ! -d "$here/lib/fprime-vxworks/VxWorks/Drv" ]; then
    echo "$0: the submodules are not checked out: git submodule update --init" >&2
    exit 2
fi

mkdir -p "$copy"
copy=$(cd "$copy" && pwd)
(cd "$here" && git ls-files -z -- . ':!lib/fprime' ':!lib/fprime-vxworks' | tar -c --null -T -) | tar -x -C "$copy"

# The overlays' projects take their version from git
git -C "$copy" init --quiet
clone() { # <repository> <directory> <commit for devel>
    if [ "$release" != devel ]; then
        git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$release" "$1" "$2"
        return
    fi
    git init --quiet "$2"
    git -C "$2" fetch --quiet --depth 1 "$1" "$3"
    git -C "$2" -c advice.detachedHead=false checkout --quiet FETCH_HEAD
}
commit() {
    git -C "$1" add -A 2> /dev/null
    git -C "$1" -c user.name=wsts -c user.email=wsts@localhost -c commit.gpgsign=false commit --quiet -m "$2"
}
clone https://github.com/nasa/fprime "$copy/lib/fprime" "$devel_fprime"
git -C "$copy/lib/fprime" submodule update --quiet --init --depth 1 googletest
clone https://github.com/fprime-community/fprime-vxworks "$copy/lib/fprime-vxworks" "$devel_vxworks"

# The example's flight computer has a UART driver that fprime-vxworks got with v4.4. A surrogate
# replaces it in the simulation: only its model and header are read
if [ ! -d "$copy/lib/fprime-vxworks/VxWorks/Drv" ]; then
    cp -r "$here/lib/fprime-vxworks/VxWorks/Drv" "$copy/lib/fprime-vxworks/VxWorks/Drv"
    echo 'add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/VxWorks/Drv")' >> "$copy/lib/fprime-vxworks/library.cmake"
    commit "$copy/lib/fprime-vxworks" "The UART driver of v4.4"
fi

if [ -n "$ref" ]; then
    # The framework's reference deployment, moved out of it into a project of its own, as flight
    # projects are laid out: inside the framework it would be defined twice
    rm -r "$copy"/examples
    mkdir -p "$copy/examples/ref/lib"
    mv "$copy/lib/fprime/Ref" "$copy/examples/ref/Ref"
    ln -s ../../../lib/fprime "$copy/examples/ref/lib/fprime"
    rm "$copy/examples/ref/Ref/settings.ini"
    printf '[fprime]\nframework_path: ./lib/fprime\n' > "$copy/examples/ref/settings.ini"
    {
        echo 'cmake_minimum_required(VERSION 3.16)'
        echo 'project(RefProject C CXX)'
        echo 'include("${CMAKE_CURRENT_LIST_DIR}/lib/fprime/cmake/FPrime.cmake")'
        echo 'fprime_setup_included_code()'
        echo 'add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Ref")'
    } > "$copy/examples/ref/CMakeLists.txt"
    {
        sed -n '/^add_fprime_subdirectory/p' "$copy/examples/ref/Ref/CMakeLists.txt"
        echo 'register_fprime_deployment(Ref SOURCES "${CMAKE_CURRENT_LIST_DIR}/Main.cpp" DEPENDS Ref_Top)'
    } > "$copy/examples/ref/CMakeLists.ref"
    mv "$copy/examples/ref/CMakeLists.ref" "$copy/examples/ref/Ref/CMakeLists.txt"
    commit "$copy/lib/fprime" "Ref moved out"
else
    # Names of v4.4 in the examples' own code: what they were before
    before() {
        grep -rlZ "$1" "$copy/examples" --include='*.fpp' --include='*.cpp' --include='*.yaml' --include=CMakeLists.txt \
            | xargs -0 sed -i "s/$1/$2/g"
    }
    if [ "$release" != devel ]; then
        before PosixUartDriver LinuxUartDriver
        before 'prmDb\.configureSandbox' prmDb.configureLoadSandbox
        # Configuration that came with v4.4
        sed -i '/# Aggregator configuration/d; /module Aggregator {/,/^    }/d' \
            "$copy/examples/mission/config/project/ComCcsdsConfig.fpp"
    fi

    # What is generated from it is generated again, by the release's tools
    rm -r "$copy"/examples/mission-sim/wsts "$copy"/examples/multidrop-sim/wsts
fi

commit "$copy" "fprime-wsts on F Prime $release"
echo "$copy: fprime-wsts with F Prime $release"
