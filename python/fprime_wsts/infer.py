"""What `fprime-wsts init` can answer for itself, from flight code and the trial generation.

A starter manifest marks as `TODO` what only somebody who knows the project can say. What is
written in the project already is not such a question: how the entry points are called, the
opcode a command splitter routes from, an operating system API the toolkit has a shim for, a
module that has a stub for builds without the target's SDK. Each answer here is either read
from a literal in flight code or tried out by generating with it; one that does not hold is
not written, and stays a question.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

# ----------------------------------------------------------------------
# Entry points: the call that starts a deployment without a main()
# ----------------------------------------------------------------------

SIGNATURE = re.compile(r"\b(\w+)\s*\(([^()]*)\)\s*$")
STOPS = re.compile(r"stop|tear_?down|shut_?down|exit|quit|halt", re.I)
#: In order of preference: `xStart` is the entry point of a deployment that also has an `xInit`
STARTS = [re.compile(r"start|run|launch|boot|main|entry", re.I), re.compile(r"init|set_?up", re.I)]
HOST_NAMES = {"hostname", "host", "address", "addr", "ip", "ipaddress", "ipaddr"}
PORT_NAMES = {"port", "portnumber", "portnum"}
INTEGER = re.compile(r"(?:(?:unsigned|signed|long|short|int|char|bool|size_t|[UI](?:8|16|32|64)|u?int(?:8|16|32|64)_t)\s*)+")
TEXT = re.compile(r"char\s*\*")


@dataclass
class EntryCalls:
    start: str
    stop: str = ""
    #: Parameters nothing says the value of, as written: they are given a zero or an empty string
    assumed: List[str] = field(default_factory=list)
    #: False when a parameter is of a type no value can be made up for: `start` then holds a TODO
    complete: bool = True


def _signature(entry: str) -> Optional[Tuple[str, List[str]]]:
    match = SIGNATURE.search(entry)
    if not match:
        return None
    inside = match.group(2).strip()
    return match.group(1), [] if inside in ("", "void") else [p.strip() for p in inside.split(",")]


def _call(name: str, parameters: List[str]) -> EntryCalls:
    call = EntryCalls("")
    arguments = []
    for parameter in parameters:
        parameter = " ".join(parameter.split("=")[0].split())
        match = re.match(r"(.*?[\s*&])(\w+)(\s*\[\s*\])?$", parameter)
        kind, called = (match.group(1), match.group(2)) if match else (parameter, "")
        kind = re.sub(r"\b(const|volatile)\b", "", kind).strip() + ("*" if match and match.group(3) else "")
        plain = called.lower().replace("_", "")
        text, integer = TEXT.fullmatch(kind) is not None, INTEGER.fullmatch(kind) is not None
        if text and plain in HOST_NAMES:
            arguments.append("hostname")
        elif integer and plain in PORT_NAMES:
            arguments.append("port")
        elif text or integer:
            arguments.append('""' if text else "0")
            call.assumed.append(parameter)
        else:
            arguments.append("TODO")
            call.assumed.append(parameter)
            call.complete = False
    call.start = f"{name}({', '.join(arguments)})"
    return call


def entry_calls(entries: Iterable[str]) -> Optional[EntryCalls]:
    """The calls that start and stop a deployment, from the entry points the survey found
    (`Entry.cpp:24: extern "C" int cdhStart(const char* hostname, int port)`). None when it is not
    plain which of them starts it."""
    signatures = [s for s in map(_signature, entries) if s]
    stops = [s for s in signatures if STOPS.search(s[0])]
    others = [s for s in signatures if s not in stops]
    for pattern in STARTS:
        starts = [s for s in others if pattern.search(s[0])]
        if len(starts) > 1:
            return None
        if starts:
            calls = _call(*starts[0])
            if len(stops) == 1:
                stop = _call(*stops[0])
                calls.stop = stop.start
                calls.assumed += stop.assumed
                calls.complete = calls.complete and stop.complete
            return calls
    return None


# ----------------------------------------------------------------------
# Command splitters: the IDs that reach each computer
# ----------------------------------------------------------------------

NUMBER = r"(0[xX][0-9a-fA-F']+|\d[\d']*)[uUlL]*\b"


def splitter_base(sources: Iterable[Path], splitters: Iterable[str]) -> Optional[int]:
    """The opcode a deployment's one command splitter sends to the other computer from: the literal,
    or the constant with one value, that its configure() is given"""
    names = [name.rsplit(".", 1)[-1] for name in splitters]
    if len(names) != 1:
        return None
    text = "\n".join(re.sub(r"//[^\n]*|/\*.*?\*/", "", source.read_text(errors="replace"), flags=re.S) for source in sources)
    arguments = {a.strip() for a in re.findall(rf"\b{re.escape(names[0])}\s*\.\s*configure\s*\(([^()]*)\)", text)}
    if len(arguments) != 1:
        return None
    argument = arguments.pop()
    literal = re.fullmatch(NUMBER, argument)
    if literal:
        return int(literal.group(1).replace("'", ""), 0)
    constant = re.fullmatch(r"(?:\w+\s*::\s*)*(\w+)", argument)
    if not constant:
        return None
    # `X = 0x1000`, `X{0x1000}`, `#define X 0x1000`, and nothing after the number that would change it
    values = re.findall(rf"\b{constant.group(1)}\s*(?:=\s*|\{{\s*|[ \t]+\(?){NUMBER}(?=\s*(?:[,;}})]|$))", text, re.M)
    found = {int(value.replace("'", ""), 0) for value in values}
    return found.pop() if len(found) == 1 else None


def id_windows(elements: Dict[str, dict]) -> Dict[str, Tuple[int, int]]:
    """The `ids` of the two elements of a system joined by one command splitter: below its opcode base
    stays with the computer that has it, the rest goes to the other. Empty when flight's own IDs
    are not on those sides. `elements`: the survey's analysis of each, by name."""
    local = [name for name, d in elements.items() if d.get("splitters")]
    if len(elements) != 2 or len(local) != 1:
        return {}
    base = elements[local[0]].get("splitter_base")
    remote = next(name for name in elements if name != local[0])
    ranges = {name: d.get("id_range") for name, d in elements.items()}
    if not base or not all(ranges.values()):
        return {}
    if int(ranges[local[0]][1], 16) >= base or int(ranges[remote][0], 16) < base:
        return {}
    return {local[0]: (0, base - 1), remote: (base, 0xFFFFFFFF)}


# ----------------------------------------------------------------------
# From a trial generation: what the build needs
# ----------------------------------------------------------------------


def blocked_modules(missing: Iterable[dict]) -> Dict[str, set]:
    """Module -> what it needs that the host lacks, from hostcheck.probe()"""
    found: Dict[str, set] = {}
    for item in missing:
        for need in item.get("needed_by", []):
            found.setdefault(need["module"], set()).add((item["kind"], item["name"]))
    return found


def stub_candidates(requirements: dict, missing: Iterable[dict]) -> List[str]:
    """Modules that cannot be built here as in flight and have a variant for unit tests"""
    blocked = blocked_modules(missing)
    return [m["module"] for m in requirements.get("modules", [])
            if m.get("has_stub_variant") and not m.get("stub_variant") and m["module"] in blocked]
