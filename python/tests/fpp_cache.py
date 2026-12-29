"""What the FPP tools answered, kept for the next test that asks the same.

Most of the time of these tests goes into the FPP tools, run on a model that another test has
had analysed already: the example's flight topology, or an overlay that differs only in the
temporary directory it is in. The four functions of `fprime_wsts.fpp` that run a tool are
wrapped here for the tests, and only for them. An answer is found by everything it depends on:

- the function and the FPP tools (their files' content: every CI run installs them anew),
- the names of the files given, in their order,
- the content of these files, of what they include, and for `depend` of every file in the
  location file, since it follows definitions into them,
- the wrapper's own source, `fpp.py`, which turns the tools' output into a `Model`, and `fpp_native.py`,
  which does it with FPP's Python bindings, and the version of these.

A change to any of them is another key, so that the tools run again. Failures are not kept.
Temporary directories are taken out of names and content before the comparison and put back
into the answer. They are numbered in the order they sort in, as the tools sort by name.

Answers are kept in `build-fpp-cache/` beside this file (`WSTS_TEST_FPP_CACHE=<directory>`
for elsewhere, `=off` to run the tools every time). It is safe to delete.
"""

import fcntl
import hashlib
import importlib.metadata
import io
import os
import pickle
import re
import shutil
import time
from pathlib import Path

from fprime_wsts import fpp, fpp_native

#: Longest an answer is kept that no test has asked for
KEEP_DAYS = 14

INCLUDE = re.compile(r'^\s*include\s+"([^"]+)"', re.M)
LOCATED = re.compile(r'\bat\s+"([^"]+)"')
#: The scratch directories of the generator, and the directory pytest gives a test or a fixture
TEMPORARY = re.compile(r"wsts-(?:work|check|scaffold|survey|trial)-\w+|pytest-of-[^/\s\"]+/pytest-\d+/(?:popen-gw\d+/)?[^/\s\"]+")
TOKEN = re.compile(r"@TMP(\d+)@")


def tools_identity():
    """Names the FPP tools on PATH, or None when they are not there"""
    launcher = shutil.which("fpp-to-json")
    if launcher is None:
        return None
    try:
        import fprime_fpp
    except ImportError:
        return None
    directory = Path(fprime_fpp.__file__).parent
    parts = []
    for file in sorted(directory.iterdir()):
        if file.is_file():
            parts.append((file.name, hashlib.sha256(file.read_bytes()).hexdigest()))
    try:
        parts.append(("fprime-fpp-python", importlib.metadata.version("fprime-fpp-python")))
    except importlib.metadata.PackageNotFoundError:
        pass
    return repr(parts)


def read_with_includes(path: Path, found: dict) -> None:
    """The content of an FPP file and of every file it includes, into `found`"""
    if path in found:
        return
    try:
        found[path] = text = path.read_text(errors="replace")
    except OSError:
        found[path] = None  # as much a part of the key as its content
        return
    for name in INCLUDE.findall(text):
        read_with_includes(Path(os.path.normpath(path.parent / name)), found)


class Names:
    """The temporary directories in a question, and the numbers that stand for them"""

    def __init__(self, texts):
        self.names = sorted({name for text in texts for name in TEMPORARY.findall(text)})
        self.numbers = {name: f"@TMP{i}@" for i, name in enumerate(self.names)}

    def out(self, text: str) -> str:
        return TEMPORARY.sub(lambda m: self.numbers.get(m.group(0), m.group(0)), text)

    def back(self, text: str) -> str:
        return TOKEN.sub(lambda m: self.names[int(m.group(1))], text)


class Pickler(pickle.Pickler):
    """Keeps paths apart, so that temporary directories can be put back into them"""

    def __init__(self, file, names):
        super().__init__(file, protocol=pickle.HIGHEST_PROTOCOL)
        self.names = names

    def persistent_id(self, value):
        return self.names.out(str(value)) if isinstance(value, Path) else None


class Unpickler(pickle.Unpickler):
    def __init__(self, file, names):
        super().__init__(file)
        self.names = names
        self.paths: dict = {}  # a path comes hundreds of times in a model

    def persistent_load(self, text):
        if text not in self.paths:
            self.paths[text] = Path(self.names.back(text))
        return self.paths[text]


class Cache:
    def __init__(self, directory: Path, tools: str):
        self.directory = directory
        self.launchers = {tool: shutil.which(tool) for tool in ("fpp-locate-defs", "fpp-depend", "fpp-check", "fpp-to-json")}
        code = b"".join(Path(f).read_bytes() for f in (__file__, fpp.__file__, fpp_native.__file__))
        self.base = hashlib.sha256(tools.encode() + code).hexdigest()
        self.hits = self.misses = 0
        directory.mkdir(parents=True, exist_ok=True)

    def usable(self) -> bool:
        """Not where a test puts tools of its own on PATH"""
        return all(shutil.which(tool) == path for tool, path in self.launchers.items())

    def answer(self, function: str, files, located, run):
        """What `run()` returns, from the cache if it is there. `files` are the function's
        arguments, `located` more files whose content counts"""
        if not self.usable():
            return run()
        content: dict = {}
        for file in [*files, *located]:
            read_with_includes(Path(file), content)
        texts = [str(f) for f in files] + ["|"]
        for path, text in content.items():
            texts += [str(path), "missing" if text is None else "=" + text]
        names = Names(texts)
        key = hashlib.sha256(f"{self.base}\0{function}\0".encode())
        for text in texts:
            data = names.out(text).encode(errors="replace")
            key.update(b"%d:" % len(data) + data)
        entry = self.directory / key.hexdigest()
        # Another worker may be asking the same: one runs the tool, the others wait for its answer
        with open(self.directory / f"lock-{entry.name[:2]}", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return self.look_up(entry, names, run)

    def look_up(self, entry: Path, names: Names, run):
        try:
            answer = Unpickler(io.BytesIO(entry.read_bytes()), names).load()
            os.utime(entry)
            self.hits += 1
            return answer
        except FileNotFoundError:
            pass
        self.misses += 1
        answer = run()
        data = io.BytesIO()
        Pickler(data, names).dump(answer)
        if TEMPORARY.search(data.getvalue().decode("latin-1")):
            return answer  # names a directory of this run that the question did not: no use to another
        scratch = entry.with_name(f"{entry.name}.{os.getpid()}")
        scratch.write_bytes(data.getvalue())
        scratch.replace(entry)  # whole or not at all: other workers read it
        return answer

    def prune(self) -> None:
        oldest = time.time() - KEEP_DAYS * 86400
        for entry in self.directory.iterdir():
            try:
                if entry.stat().st_mtime < oldest:
                    entry.unlink()
            except FileNotFoundError:
                pass  # another worker did


def install():
    """Wrap the functions of `fpp` that run a tool. Returns the cache, or None without FPP tools
    or with the cache off"""
    where = os.environ.get("WSTS_TEST_FPP_CACHE") or str(Path(__file__).resolve().parent / "build-fpp-cache")
    if where == "off":
        return None
    tools = tools_identity()
    if tools is None:
        return None
    cache = Cache(Path(where), tools)
    locate_defs, depend, check, analyze = fpp.locate_defs, fpp.depend, fpp.check, fpp.analyze

    def cached_locate_defs(work, candidates):
        def run():
            located = locate_defs(work, candidates)
            # The location file has names relative to `work`, which is at another depth next time
            text = (work / "locs.fpp").read_text()
            return located, LOCATED.sub(lambda m: f'at "{(work / m.group(1)).resolve()}"', text).split("\n")

        located, lines = cache.answer("locate_defs", candidates, [], lambda: _paths(run()))
        work.mkdir(parents=True, exist_ok=True)
        (work / "locs.fpp").write_text("\n".join(
            line if path is None else f'{line} at "{os.path.relpath(path, work.resolve())}"' for line, path in lines))
        return located

    def cached_depend(work, sources):
        locations = (work / "locs.fpp").read_text()
        located = sorted({(work / name).resolve() for name in LOCATED.findall(locations)})
        return cache.answer("depend", sources, located, lambda: depend(work, sources))

    def cached_check(work, files):
        return cache.answer("check", files, [], lambda: check(work, files))

    def cached_analyze(work, files):
        return cache.answer("analyze", files, [], lambda: analyze(work, files))

    fpp.locate_defs, fpp.depend, fpp.check, fpp.analyze = cached_locate_defs, cached_depend, cached_check, cached_analyze
    return cache


def _paths(result):
    """The lines of a location file with their paths apart, as `Path`s"""
    located, lines = result
    split = []
    for line in lines:
        match = LOCATED.search(line)
        split.append((line[:match.start()].rstrip(), Path(match.group(1))) if match else (line, None))
    return located, split
