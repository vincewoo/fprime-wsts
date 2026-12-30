#!/usr/bin/env python3
"""Which checks a change can affect: what CI runs on a pull request, and what to run before one.

    tests/affected.py                      # changes since main, uncommitted ones included
    tests/affected.py --base HEAD~1        # since another commit
    tests/affected.py docs/design.md       # these files

prints the commands. CI (`.github/workflows/ci.yml`) takes the jobs with `--github`. A push to
main runs everything, whatever changed.

The rules go by path and leave a check out only where the files changed are no input of it.
A file that no rule names affects every check, so a new part of the repository is tested until
somebody adds a rule for it. `python/tests/test_affected.py` holds the rules.
"""

import argparse
import fnmatch
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

#: The end-to-end tests: a simulated build each, and tests against it running. CI starts one job for
#: each `shards`, which run every n-th test file
E2E = {
    # Cdh with a radio-like ground link
    "radio": {
        "name": "ground relay",
        "manifest": "examples/mission-sim/cdh-radio.yaml",
        "tests": "tests/e2e-radio",
        "directory": "examples/mission-sim/wsts/CdhRadio",
        "option": "--wsts-deployment",
        "dictionary": "build-artifacts/Linux/Cdh/dict/CdhTopologyDictionary.json",
    },
    # A host and three boards on one shared serial line
    "multidrop": {
        "name": "bus link",
        "manifest": "examples/multidrop-sim/wsts-system.yaml",
        "tests": "tests/e2e-multidrop",
        "directory": "examples/multidrop-sim/wsts/MultiDrop",
        "option": "--wsts-system",
        "dictionary": "wsts-logs/MultiDropDictionary.json",
        "stepped": True,  # once more on simulated time, against the same build
    },
    # A VxWorks and a Linux computer joined by a hub
    "mission": {
        "name": "Mission system",
        "manifest": "examples/mission-sim/wsts-system.yaml",
        "tests": "tests/e2e",
        "directory": "examples/mission-sim/wsts/Mission",
        "option": "--wsts-system",
        "dictionary": "wsts-logs/MissionDictionary.json",
        "shards": 2,
    },
}

#: Each check, in the order to run them: the one that says something soonest first
CHECKS = ["python", "core", *E2E, "package", "release-core", "release-ref", "release-devel", "release-zephyr", "release-samd",
          *(f"release-{name}" for name in E2E)]
#: Those that only CI runs: installed with pip from an archive, and the same on older F Prime releases:
#: v4.3, and v4.1 and v4.2 with the framework's Ref in place of the examples (release-ref). And on its
#: development branch (release-devel: the Mission system). And a microcontroller's flight software: F Prime's
#: reference project for Zephyr (release-zephyr), and that of fprime-samd, which runs without an operating
#: system (release-samd), both on commits of that branch
CI_ONLY = {"package", *(name for name in CHECKS if name.startswith("release-"))}

ALL = frozenset(CHECKS)
RELEASE = {name for name in CHECKS if name.startswith("release-")}

#: The first pattern that matches a file says which checks it is an input of. `*` matches `/` too
RULES = [
    # Read by nobody but people. The generated reports (examples/**/wsts-report.md) are compared, the
    # skills are linked into projects, and LICENSE and NOTICE are in the package: not these
    ("docs/*", set()),
    ("docs-site/*", set()),
    ("mkdocs.yml", set()),
    (".github/workflows/docs.yml", set()),
    ("README.md", set()),
    ("AGENTS.md", set()),
    ("CLAUDE.md", set()),
    ("examples/README.md", set()),
    # Tests
    ("python/tests/*", {"python"}),
    ("tests/e2e/*", {"mission", "release-mission", "release-devel"}),
    ("tests/e2e-radio/*", {"radio", "release-radio"}),
    ("tests/e2e-multidrop/*", {"multidrop", "release-multidrop"}),
    ("tests/e2e-ref/*", {"release-ref"}),
    ("tests/e2e-zephyr/*", {"release-zephyr"}),
    ("tests/e2e-samd/*", {"release-samd"}),
    ("tests/e2e-samd-own/*", {"release-samd"}),
    ("tests/chip/*", {"python", "release-samd"}),  # a program built for the chip, and how deep its stack gets
    ("tests/release/samd*", {"release-samd"}),
    ("tests/release/own-shapes/*", {"python", "release-samd"}),
    ("Wsts/Samd21/*", {"python", "release-samd"}),  # built only where fprime-samd is a library
    ("tests/release/*", RELEASE),
    ("tests/affected.py", {"python"}),
    ("Wsts/*/test/*", {"core", "release-core"}),
    # Inputs of some
    (".claude/*", {"python"}),
    ("examples/multidrop/*", {"python", "core", "multidrop", "release-multidrop"}),
    ("examples/multidrop-sim/*", {"python", "core", "multidrop", "release-multidrop"}),
    ("examples/mission/*", ALL - {"package", "release-core", "release-ref", "release-zephyr", "release-samd", "multidrop", "release-multidrop"}),
    ("examples/mission-sim/*", ALL - {"package", "release-core", "release-ref", "release-zephyr", "release-samd", "multidrop", "release-multidrop"}),
    ("python/*", ALL - {"release-core"}),  # which compiles and runs C++ only
]


def checks_of(file: str) -> frozenset:
    """The checks a file (relative to the repository) is an input of"""
    for pattern, checks in RULES:
        if fnmatch.fnmatchcase(file, pattern):
            return frozenset(checks)
    return ALL


def affected(files) -> list:
    """The checks that a change of `files` can affect, in the order of CHECKS"""
    found = set()
    for file in files:
        found |= checks_of(file)
    return [name for name in CHECKS if name in found]


def commands(check: str) -> list:
    """What to run in a checkout for a check"""
    if check == "python":
        return ["pytest python/tests -n auto --dist worksteal"]
    if check == "core":
        return [*(f"fprime-wsts generate {e2e['manifest']} --check" for e2e in E2E.values()),
                "fprime-util generate --ut  # once",
                *(f"(cd Wsts/{part} && fprime-util check)" for part in ("Core", "Os", "VxWorks", "Zephyr", "CortexM", "Heap"))]
    e2e = E2E[check]
    test = (f"pytest {e2e['tests']} -p fprime_wsts.pytest_plugin {e2e['option']} {e2e['directory']} --wsts-auto-ports "
            f"--wsts-gds --dictionary {e2e['directory']}/{e2e['dictionary']}")
    return [f"fprime-wsts build {e2e['directory']}", test, *([f"{test} --wsts-stepped"] if e2e.get("stepped") else [])]


def matrix(checks: list, prefix: str = "") -> list:
    """The jobs of a CI matrix for the end-to-end checks among `checks`"""
    jobs = []
    for name, e2e in E2E.items():
        shards = e2e.get("shards", 1)
        for shard in range(1, shards + 1) if prefix + name in checks else []:
            jobs.append({
                "stepped": False, **e2e, "id": f"{name}-{shard}" if shards > 1 else name, "system": name,
                "name": f"{e2e['name']} ({shard} of {shards})" if shards > 1 else e2e["name"],
                "shard": shard, "shards": shards})
    return jobs


def git(*args) -> str:
    return subprocess.run(["git", *args], cwd=REPO, check=True, capture_output=True, text=True).stdout


def changed(base: str) -> list:
    """Files that differ from where `base` was left, in commits or not, and new ones. A file that was
    renamed counts under both names"""
    start = git("merge-base", base, "HEAD").strip()
    files = git("diff", "--name-only", "--no-renames", "-z", start).split("\0")
    files += git("ls-files", "--others", "--exclude-standard", "-z").split("\0")
    return sorted({f for f in files if f})


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("files", nargs="*", help="files changed, relative to the repository (default: what git says)")
    parser.add_argument("--base", default="origin/main", help="what to compare with (default: origin/main)")
    parser.add_argument("--all", action="store_true", help="every check, whatever changed")
    parser.add_argument("--github", action="store_true", help="print the jobs of ci.yml, for $GITHUB_OUTPUT")
    args = parser.parse_args(argv)
    files = args.files or ([] if args.all else changed(args.base))
    checks = list(CHECKS) if args.all else affected(files)
    if args.github:
        print("checks=" + json.dumps([c for c in checks if c.removeprefix("release-") not in E2E]))
        print("e2e=" + json.dumps(matrix(checks)))
        print("release=" + json.dumps(matrix(checks, "release-")))
        for file in files:
            print(f"{file}: {' '.join(affected([file])) or 'nothing'}", file=sys.stderr)
        return 0
    if not checks:
        print("Nothing to run: no check reads what changed.")
        return 0
    for name in checks:
        if name not in CI_ONLY:
            print("\n".join(commands(name)))
    elsewhere = [name for name in checks if name in CI_ONLY]
    if elsewhere:
        print(f"# CI also runs: {', '.join(elsewhere)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
