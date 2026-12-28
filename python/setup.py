"""Puts the rest of the toolkit into the package: the C++ library, the catalog and the schemas
are outside `python/`, where a simulated build finds them in a checkout. An installed package
carries them in `fprime_wsts/_toolkit` (`fprime_wsts.manifest.TOOLKIT_ROOT`), with the commit it
was built from (`source.json`), which is what `fprime-wsts init` pins in a simulation project.
An editable install uses the checkout itself and copies nothing. The rest is in pyproject.toml."""

import json
import re
import shutil
import subprocess
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py
from setuptools.command.sdist import sdist

HERE = Path(__file__).resolve().parent
CHECKOUT = HERE.parent
CARRIED = ["Wsts", "catalog", "schemas", "library.cmake", "LICENSE", "NOTICE"]
IGNORED = shutil.ignore_patterns("build-*", "__pycache__", "*.pyc", "seed-history")
REPOSITORY = "https://github.com/vincewoo/fprime-wsts.git"


def git(*args):
    try:
        result = subprocess.run(["git", *args], cwd=CHECKOUT, capture_output=True, text=True)
    except OSError:
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def source():
    """The commit this is built from: git's, or what `git archive` (GitHub's archives of a branch
    or tag) wrote into .git_archival.txt. Empty when neither says."""
    if (CHECKOUT / ".git").exists():
        url = re.sub(r"^(\w+://)[^/@]+@", r"\1", git("config", "--get", "remote.origin.url"))
        return {"commit": git("rev-parse", "HEAD"), "url": url or REPOSITORY,
                "modified": bool(git("status", "--porcelain", "--untracked-files=no"))}
    commit = (HERE / ".git_archival.txt").read_text().strip()
    return {"commit": commit if re.fullmatch(r"[0-9a-f]{40}", commit) else "", "url": REPOSITORY, "modified": False}


def carry(package):
    """Write `_toolkit` into the package directory `package`"""
    target = Path(package) / "_toolkit"
    shutil.rmtree(target, ignore_errors=True)
    unpacked = HERE / "fprime_wsts" / "_toolkit"
    if unpacked.is_dir():  # a source distribution, made by `sdist` below
        shutil.copytree(unpacked, target)
        return
    target.mkdir(parents=True)
    for name in CARRIED:
        path = CHECKOUT / name
        if path.is_dir():
            shutil.copytree(path, target / name, ignore=IGNORED)
        else:
            shutil.copy2(path, target / name)
    (target / "source.json").write_text(json.dumps(source(), indent=2) + "\n")


class BuildPy(build_py):
    def run(self):
        super().run()
        if not self.editable_mode:
            carry(Path(self.build_lib) / "fprime_wsts")


class Sdist(sdist):
    def make_release_tree(self, base_dir, files):
        super().make_release_tree(base_dir, files)
        carry(Path(base_dir) / "fprime_wsts")


setup(cmdclass={"build_py": BuildPy, "sdist": Sdist})
