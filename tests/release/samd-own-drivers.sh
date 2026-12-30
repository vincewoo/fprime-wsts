#!/bin/bash
# A simulation of a microcontroller project whose drivers are its own, made as docs/samd.md says to make
# one: `init`, the `scaffold` commands that the manifest it wrote lists, and `build`. Nothing is written by
# hand, and tests/e2e-samd-own runs what comes out.
#
#   tests/release/samd-own-drivers.sh ../samd-reference ../samd-own-sim
#
# The first is the project that tests/release/samd.sh has fetched. A copy of it beside the simulation, with
# `-flight` after its name, gets the drivers (samd-own-drivers.patch).
set -euo pipefail

if [ $# -ne 2 ] || [ ! -d "$1" ]; then
    echo "usage: $0 <reference project> <new simulation directory>" >&2
    exit 2
fi
if [ -e "$2" ] || [ -e "$2-flight" ]; then
    echo "$0: $2 or $2-flight exists" >&2
    exit 2
fi
here=$(cd "$(dirname "$0")" && pwd)
cp -r "$1" "$2-flight"
git -C "$2-flight" apply "$here/samd-own-drivers.patch"
cp -r "$here/own-shapes" "$2-flight/Shapes"
fprime-wsts init "$2-flight" --deployment CuriosityReference --output "$2" --no-submodule
cd "$2"
commands=$(grep -oE 'fprime-wsts scaffold [A-Za-z0-9_.]+' wsts.yaml)
test "$(wc -l <<< "$commands")" -eq 4
while read -r command; do
    $command
done <<< "$commands"
fprime-wsts build wsts.yaml

# Drivers in other shapes, which nothing here uses: what `scaffold` writes for each compiles
printf '\ncmake:\n  extra_subdirectories: [Shapes]\n' >> wsts.yaml
targets=()
for shape in $(sed -nE 's/^ +(passive|active) component (\w+).*/\2/p' "$here/own-shapes/OwnShapes.fpp"); do
    fprime-wsts scaffold "Shapes.$shape"
    targets+=("Surrogates_Sim$shape")
done
test "${#targets[@]}" -eq 9
fprime-wsts build wsts.yaml
cmake --build wsts/CuriosityReference/build-fprime-automatic-native --target "${targets[@]}"
