"""The memory of a microcontroller, read from the program file (`.elf`) built for it (docs/user-guide/memory.md).

A simulated deployment has the workstation's memory: pointers are twice as wide, frames of the stack
half as large again or more, and there are gigabytes of it. What does carry over is which function calls
which. So the numbers come from the chip's own program, and the calls from the run:

* `Image` reads the program: how much RAM its variables take, what is left for the stack and the heap,
  the stack frame of every function (from its instructions: Thumb code of a Cortex-M), and what each
  function calls directly.
* `table()` writes, for a simulated deployment's executable, what each of its functions takes on the
  chip. `Wsts/Core/Memory.cpp` reads it and adds the frames up as the run enters functions
  (`-finstrument-functions`, which `generate` turns on for a manifest with `memory`).

Drivers that a surrogate stands in for do not run, and nor do interrupt handlers. Theirs is the deepest
chain of calls there is in the program file. A call through a pointer is followed there only where the
topology says where it goes; the others are listed.

Nothing here needs a cross compiler, nor a package besides the toolkit's own.
"""

from __future__ import annotations

import argparse
import bisect
import functools
import json
import re
import shutil
import struct
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

from .manifest import WstsError

#: What an exception pushes: eight registers, and with a floating point unit eighteen more
EXCEPTION_FRAME, EXCEPTION_FRAME_FPU = 32, 104
#: On top of either: the processor aligns the stack to eight bytes
EXCEPTION_ALIGN = 4
#: Functions of the C library that take memory from the heap
HEAP_FUNCTIONS = {"malloc", "_malloc_r", "_sbrk", "_sbrk_r", "calloc", "realloc", "__wrap_malloc"}
#: Vectors of a Cortex-M that no program returns from, or that are not used: not interrupts of a run
SYSTEM_VECTORS = {2: "NMI", 3: "HardFault", 4: "MemManage", 5: "BusFault", 6: "UsageFault"}
#: What stops the program: its need is told apart, since nothing after it matters
ASSERTS = re.compile(r"Assert|^__assert_func$|^abort$|^__cxa_pure_virtual$|::terminate$")
#: Name prefixes of what the simulation's own compiler flags leave out (functions of its C++ library)
LIBRARY = ("std::", "__gnu", "__cxx", "operator new", "operator delete", "void std::", "bool std::")

SHF_WRITE, SHF_ALLOC, SHF_EXECINSTR = 1, 2, 4
SHT_NOBITS = 8


class ElfError(WstsError):
    pass


@dataclass
class Section:
    name: str
    type: int
    flags: int
    address: int
    offset: int
    size: int
    link: int
    entry: int

    @property
    def end(self) -> int:
        return self.address + self.size


@dataclass
class Symbol:
    name: str
    value: int
    size: int
    kind: int  # 1 an object, 2 a function
    section: int


class Elf:
    """Sections and symbols of a little-endian ELF file, 32 or 64 bits wide"""

    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            self.data = self.path.read_bytes()
        except OSError as error:
            raise ElfError(f"{path}: {error.strerror or error}") from None
        data = self.data
        if data[:4] != b"\x7fELF":
            raise ElfError(f"{path} is not an ELF file: name the program as the linker writes it (.elf), not a .hex, "
                           ".bin or .uf2 made from it")
        if len(data) < 52 or data[4] not in (1, 2) or data[5] != 1:
            raise ElfError(f"{path}: not a little-endian ELF file")
        self.wide = data[4] == 2
        try:
            self._read()
        except (struct.error, IndexError, UnicodeDecodeError) as error:
            raise ElfError(f"{path}: damaged, or cut off ({error})") from None

    def _read(self) -> None:
        data = self.data
        self.machine = struct.unpack_from("<H", data, 18)[0]
        if self.wide:
            segments, table = struct.unpack_from("<QQ", data, 32)
            segment_size, segment_count, size, count, names = struct.unpack_from("<HHHHH", data, 54)
        else:
            segments, table = struct.unpack_from("<II", data, 28)
            segment_size, segment_count, size, count, names = struct.unpack_from("<HHHHH", data, 42)
        raw = []
        for i in range(count):
            at = table + i * size
            if self.wide:
                name, kind, flags, address, offset, length, link, _, _, entry = struct.unpack_from("<IIQQQQIIQQ", data, at)
            else:
                name, kind, flags, address, offset, length, link, _, _, entry = struct.unpack_from("<10I", data, at)
            raw.append((name, Section("", kind, flags, address, offset, length, link, entry)))
        self.sections = [section for _, section in raw]
        for name, section in raw:
            section.name = self._string(self.sections[names], name)
        # The lowest address that is loaded: what addresses of the file count from in a process
        loads = []
        for i in range(segment_count):
            at = segments + i * segment_size
            if struct.unpack_from("<I", data, at)[0] == 1:
                loads.append(struct.unpack_from("<Q", data, at + 16)[0] if self.wide
                             else struct.unpack_from("<I", data, at + 8)[0])
        self.base = min(loads, default=0)
        self.symbols: List[Symbol] = []
        for section in self.sections:
            if section.type != 2:  # SHT_SYMTAB
                continue
            strings = self.sections[section.link]
            for at in range(section.offset, section.offset + section.size, section.entry or 16):
                if self.wide:
                    name, info, _, where, value, length = struct.unpack_from("<IBBHQQ", data, at)
                else:
                    name, value, length, info, _, where = struct.unpack_from("<IIIBBH", data, at)
                if name:
                    self.symbols.append(Symbol(self._string(strings, name), value, length, info & 0xF, where))

    def _string(self, section: Section, at: int) -> str:
        start = section.offset + at
        return self.data[start:self.data.index(b"\0", start)].decode("utf-8", "replace")

    def section_at(self, address: int) -> Optional[Section]:
        return next((s for s in self.sections if s.flags & SHF_ALLOC and s.address <= address < s.end), None)

    def read(self, address: int, size: int) -> Optional[bytes]:
        """What the file holds for an address, or None"""
        section = self.section_at(address)
        if section is None or section.type == SHT_NOBITS or address + size > section.end:
            return None
        at = section.offset + address - section.address
        return self.data[at:at + size]

    def word(self, address: int) -> Optional[int]:
        raw = self.read(address, 4)
        return struct.unpack("<I", raw)[0] if raw is not None and len(raw) == 4 else None


# ----------------------------------------------------------------------
# Names
# ----------------------------------------------------------------------

_CLONE = re.compile(r"\.(constprop|isra|part|lto_priv|cold|localalias)(\.\d+)*|\s*\[clone [^\]]*\]")


def demangle(names: List[str]) -> List[str]:
    if not names:
        return []
    tool = shutil.which("c++filt")
    if tool is None:
        raise WstsError("c++filt was not found on PATH: it comes with the host's compiler (binutils), which building "
                        "the simulation needs as well")
    answer = subprocess.run([tool], input="\n".join(names) + "\n", capture_output=True, text=True).stdout.split("\n")
    return answer[:len(names)]


def key_of(name: str) -> str:
    """A demangled name as both compilers write it: without its parameters, whose types differ
    (uint32_t is `unsigned long` on the chip and `unsigned int` on the workstation)"""
    name = name.replace("(anonymous namespace)", "{anonymous}")
    start = name.find("operator()")
    at = name.find("(", start + 10 if start >= 0 else 0)
    name = (name if at < 0 else name[:at]).replace(" const", "")
    name = re.sub(r"\b(\d+)[uU]?[lL]{0,2}\b", r"\1", name)
    return name.replace("unsigned long", "unsigned int")


def keys_of(names: List[str]) -> List[str]:
    return [key_of(name) for name in demangle([_CLONE.sub("", name) for name in names])]


def class_of(key: str) -> str:
    """`A::B::f` is of `A::B`; empty for a function outside any"""
    depth = 0
    for at in range(len(key) - 1, 0, -1):
        depth += (key[at] == ">") - (key[at] == "<")
        if depth == 0 and key[at - 1:at + 1] == "::":
            return key[:at - 1]
    return ""


# ----------------------------------------------------------------------
# The chip's program
# ----------------------------------------------------------------------


@dataclass
class Function:
    address: int
    size: int
    name: str
    key: str
    frame: int = 0
    calls: Set[int] = field(default_factory=set)
    indirect: bool = False  # it calls through a pointer
    variable: bool = False  # ... and takes a stack frame of a size known only as it runs


@dataclass(frozen=True)
class Object:
    name: str
    size: int


def _signed(value: int, bits: int) -> int:
    return value - (1 << bits) if value & (1 << (bits - 1)) else value


class Image:
    """The program of a Cortex-M, as its linker wrote it"""

    def __init__(self, path: Path, ram: Optional[int] = None, links: Iterable[Tuple[str, str]] = ()):
        self.elf = Elf(path)
        self.path = Path(path)
        if self.elf.machine != 40:
            raise ElfError(f"{path} is not a program for an ARM processor: `memory` reads those of Cortex-M chips")
        if not any(symbol.kind == 2 for symbol in self.elf.symbols):
            raise ElfError(f"{path} has no names of functions: it was stripped. Name the file as the linker writes it")
        self._functions()
        self._vectors()
        self._layout(ram)
        self._decode()
        self._links(links)

    # ---- What is in it ----

    def _functions(self) -> None:
        elf = self.elf
        found = [s for s in elf.symbols if s.kind == 2 and 0 < s.section < len(elf.sections)]
        self.functions: Dict[int, Function] = {}
        self.by_key: Dict[str, Set[int]] = {}
        for symbol, key in zip(found, keys_of([s.name for s in found])):
            address = symbol.value & ~1
            known = self.functions.get(address)
            if known is None:
                self.functions[address] = Function(address, symbol.size, symbol.name, key)
            elif symbol.size > known.size:
                known.size = symbol.size
            self.by_key.setdefault(key, set()).add(address)  # each of its names: constructors have two

    def _vectors(self) -> None:
        """The vector table: where the stack begins, and what handles each interrupt"""
        elf = self.elf
        names = {"exception_table", "__isr_vector", "__vectors", "g_pfnvectors", "_vectors", "isr_vector", "vector_table",
                 "__vector_table", "_vector_table", "vectors", "__interrupt_vector"}
        places = [s.value for s in elf.symbols if s.name.lower() in names]
        places += [s.address for s in sorted(elf.sections, key=lambda s: s.address)
                   if s.flags & SHF_ALLOC and s.type != SHT_NOBITS and s.size >= 8]
        for place in places:
            stack, reset = elf.word(place), elf.word(place + 4)
            if stack and reset and reset & 1 and (reset & ~1) in self.functions and stack % 4 == 0 and \
                    self._ram_section(stack) is not None:
                self.vectors, self.stack_top, self.reset = place, stack, reset & ~1
                break
        else:
            raise ElfError(f"{self.path}: no vector table found (the address the stack begins at, then the reset "
                           "handler): is it the program of a Cortex-M, with its start-up code?")
        table = next((s for s in elf.symbols if s.value == self.vectors and s.kind == 1 and s.size >= 64), None)
        section = elf.section_at(self.vectors)
        end = self.vectors + (table.size if table else min(section.end - self.vectors, 4 * 256))
        self.handlers: Dict[int, int] = {}  # vector number -> function
        for number, at in enumerate(range(self.vectors, end, 4)):
            value = elf.word(at)
            if number < 2 or not value:
                continue
            if value & 1 and (value & ~1) in self.functions:
                self.handlers[number] = value & ~1
            elif table is None:
                break  # past the end of a table whose size nothing tells

    def _writable(self) -> List[Section]:
        return sorted((s for s in self.elf.sections if s.flags & SHF_ALLOC and s.flags & SHF_WRITE and s.size),
                      key=lambda s: s.address)

    def _ram_section(self, stack: int) -> Optional[Section]:
        """A section of variables in the same memory as `stack`, the address the stack begins at"""
        return next((s for s in self._writable() if s.address >> 24 == (stack - 1) >> 24), None)

    def _layout(self, ram: Optional[int]) -> None:
        writable = [s for s in self._writable() if s.address >> 24 == (self.stack_top - 1) >> 24]
        self.ram_origin = min(s.address for s in writable) & ~0xFFF
        self.sections = []
        top = self.stack_top
        # A section, or a variable, that is the stack: the linker script set its size
        reserved = next(((s.address, s.end) for s in writable
                         if s.address < top <= s.end and re.search(r"stack", s.name, re.I)), None)
        if reserved is None:
            reserved = next(((s.value, s.value + s.size) for s in self.elf.symbols
                             if s.kind == 1 and s.size >= 64 and s.value + s.size == top), None)
        self.reserved = reserved is not None
        heap = [s for s in writable if re.search(r"heap", s.name, re.I) and s.type == SHT_NOBITS]
        if reserved is not None:
            self.stack_limit = reserved[0]
            self.static_end = max((s.end for s in writable), default=top)
            self.heap_size = sum(s.size for s in heap)
        else:
            # The stack grows down towards the variables, and the heap up from them
            below = [s for s in writable if s.address < top and s not in heap
                     and not re.search(r"stack", s.name, re.I)]
            self.static_end = max(s.end for s in below)
            self.stack_limit = self.static_end
            self.heap_size = 0
        self.static_used = sum(s.size for s in writable if s not in heap and not (
            reserved is not None and s.address <= reserved[0] and reserved[1] <= s.end))
        if reserved is not None:
            # A variable that is the stack lies in a section with others
            inside = next((s for s in writable if s.address <= reserved[0] and reserved[1] <= s.end), None)
            if inside is not None:
                self.static_used += inside.size - (reserved[1] - reserved[0])
        self.ram = max(top, self.static_end) - self.ram_origin
        if ram is not None:
            if self.reserved:
                raise WstsError(f"memory.ram: {self.path.name} reserves a stack of {top - self.stack_limit} bytes, "
                                "whatever the size of the chip's RAM: to see another size, link the program with it")
            self.stack_top = self.ram_origin + ram
            self.ram = ram
        self.sections = writable

    @property
    def budget(self) -> int:
        """Bytes there are for the stack; and for the heap, unless the linker script sets one apart"""
        return self.stack_top - self.stack_limit

    @property
    def uses_heap(self) -> bool:
        return any(symbol.name in HEAP_FUNCTIONS and symbol.section for symbol in self.elf.symbols)

    def largest(self, count: int = 8) -> List[Object]:
        first, last = self.ram_origin, max(s.end for s in self.sections)
        writable = {i for i, s in enumerate(self.elf.sections) if s in self.sections}
        found = {(s.value, s.size): s for s in self.elf.symbols
                 if s.kind == 1 and s.size and s.section in writable and first <= s.value < last}
        stack = (self.stack_limit, self.stack_top - self.stack_limit)
        chosen = sorted((s for at, s in found.items() if at != stack), key=lambda s: (-s.size, s.name))[:count]
        return [Object(name, s.size) for s, name in zip(chosen, demangle([s.name for s in chosen]))]

    # ---- Its instructions ----

    def _decode(self) -> None:
        # Mapping symbols say where a function has data between its instructions
        marks = sorted((s.value, s.name[1]) for s in self.elf.symbols if re.match(r"^\$[tda](\.|$)", s.name))
        addresses = [value for value, _ in marks]
        starts = sorted(self.functions)
        for number, start in enumerate(starts):
            function = self.functions[start]
            section = self.elf.section_at(start)
            if section is None or section.type == SHT_NOBITS:
                continue
            end = start + function.size if function.size else \
                min(starts[number + 1] if number + 1 < len(starts) else section.end, section.end)
            at = start
            constants: Dict[int, int] = {}  # register -> a constant it was given
            while at < end:
                mark = bisect.bisect_right(addresses, at) - 1
                if mark >= 0 and marks[mark][1] == "d" and addresses[mark] >= start:
                    at = addresses[mark + 1] if mark + 1 < len(addresses) else end
                    continue
                at += self._instruction(function, at, constants)

    def _instruction(self, function: Function, at: int, constants: Dict[int, int]) -> int:
        """Take in one instruction; returns its length"""
        raw = self.elf.read(at, 2)
        if raw is None:
            return 2
        first = struct.unpack("<H", raw)[0]
        target = None
        if first >> 11 in (0b11101, 0b11110, 0b11111):
            raw = self.elf.read(at + 2, 2)
            if raw is None:
                return 4
            second = struct.unpack("<H", raw)[0]
            if first == 0xE92D:  # push.w {...}
                function.frame += 4 * bin(second).count("1")
            elif first == 0xF84D and second & 0x0FFF == 0x0D04:  # str rN, [sp, #-4]!
                function.frame += 4
            elif first in (0xED2D, 0xED6D) and second & 0x0E00 == 0x0A00:  # vpush
                function.frame += 4 * (second & 0xFF)
            elif first in (0xF1AD, 0xF5AD) and second & 0x0F00 == 0x0D00:
                function.frame += _modified_immediate(first, second)  # sub.w sp, sp, #n
            elif first in (0xF2AD, 0xF6AD) and second & 0x0F00 == 0x0D00:  # subw sp, sp, #n
                function.frame += _plain_immediate(first, second)
            elif first in (0xEBAD, 0xEBBD) and second & 0x0F00 == 0x0D00:  # sub.w sp, sp, rN
                known = constants.get(second & 0xF)
                if known is None:
                    function.variable = True
                else:
                    function.frame += known
            elif first & 0xFBF0 == 0xF240:  # movw rN, #n
                constants[(second >> 8) & 0xF] = _plain_immediate(first, second) | (first & 0xF) << 12
            if first & 0xF800 == 0xF000 and second & 0x8000:
                if second & 0x1000:  # bl, b.w
                    sign = (first >> 10) & 1
                    high = ~(((second >> 13) & 1) ^ sign) & 1
                    low = ~(((second >> 11) & 1) ^ sign) & 1
                    offset = sign << 24 | high << 23 | low << 22 | (first & 0x3FF) << 12 | (second & 0x7FF) << 1
                    target = at + 4 + _signed(offset, 25)
                elif (first >> 6) & 0xF < 14:  # b<condition>.w
                    offset = ((first >> 10) & 1) << 20 | ((second >> 11) & 1) << 19 | ((second >> 13) & 1) << 18 | \
                        (first & 0x3F) << 12 | (second & 0x7FF) << 1
                    target = at + 4 + _signed(offset, 21)
            self._call(function, target)
            return 4
        if first & 0xFE00 == 0xB400:  # push {...}
            function.frame += 4 * bin(first & 0x1FF).count("1")
        elif first & 0xFF80 == 0xB080:  # sub sp, #n
            function.frame += 4 * (first & 0x7F)
        elif first & 0xF800 == 0x4800:  # ldr rN, [pc, #n]
            value = self.elf.word(((at + 4) & ~3) + 4 * (first & 0xFF))
            constants.pop((first >> 8) & 7, None)
            if value is not None:
                constants[(first >> 8) & 7] = value
        elif first & 0xFF87 == 0x4485:  # add sp, rN: a frame too large for one instruction
            value = _signed(constants.get((first >> 3) & 0xF, 0), 32)
            if value < 0:
                function.frame += -value
        elif first & 0xFF87 == 0x4685 and (first >> 3) & 0xF not in (7, 11):  # mov sp, rN: not the frame pointer
            function.variable = True
        elif first & 0xFF87 == 0x4780 or (first & 0xFF87 == 0x4700 and (first >> 3) & 0xF != 14 and
                                          not self._returns(at, (first >> 3) & 0xF)):  # blx rN, bx rN
            function.indirect = True
        elif first & 0xF800 == 0xE000:  # b
            target = at + 4 + _signed((first & 0x7FF) << 1, 12)
        elif first & 0xF000 == 0xD000 and (first >> 8) & 0xF < 14:  # b<condition>
            target = at + 4 + _signed((first & 0xFF) << 1, 9)
        self._call(function, target)
        return 2

    def _returns(self, at: int, register: int) -> bool:
        """`pop {rN}; bx rN`: how a Cortex-M0 returns from a function of the older instruction set"""
        raw = self.elf.read(at - 2, 2)
        before = struct.unpack("<H", raw)[0] if raw else 0
        return before & 0xFE00 == 0xBC00 and bool(before >> register & 1) if register < 8 else False

    def _call(self, function: Function, target: Optional[int]) -> None:
        if target is not None and target != function.address and target in self.functions:
            function.calls.add(target)

    # ---- What calls what ----

    def _links(self, links: Iterable[Tuple[str, str]]) -> None:
        """Calls through pointers that the topology, or a component's base class, tell the end of.
        `links` are pairs of ports as FPP names them: `Module.Component.port`"""
        self.linked: Dict[int, Set[int]] = {}
        for source, target in links:
            component, port = source.rsplit(".", 1)
            other, into = target.rsplit(".", 1)
            starts = self.by_key.get(f"{component.replace('.', '::')}ComponentBase::{port}_out", set())
            ends = self.by_key.get(f"{other.replace('.', '::')}ComponentBase::m_p_{into}_in", set())
            for start in starts:
                self.linked.setdefault(start, set()).update(ends)
        # A component's base class calls the handler of the component written on it
        for key, places in self.by_key.items():
            match = re.match(r"^(.*)ComponentBase::(?:m_p_(\w+)_in|(\w+)_handlerBase)$", key)
            if match:
                handlers = self.by_key.get(f"{match[1]}::{match[2] or match[3]}_handler", set())
                for place in places:
                    if handlers and self.functions[place].indirect:
                        self.linked.setdefault(place, set()).update(handlers)

    def callees(self, address: int) -> List[int]:
        return sorted(self.functions[address].calls | self.linked.get(address, set()))

    def deepest(self, address: int, follow=lambda address: True) -> Tuple[int, List[int]]:
        """The most stack a function takes with what it calls, and that chain. Asserts are not followed:
        nothing goes on after one. `follow` says which other functions are"""
        known: Dict[int, Tuple[int, List[int]]] = {}
        under: List[int] = []

        def walk(at: int) -> Tuple[int, List[int]]:
            if at in known:
                return known[at]
            under.append(at)
            most: Tuple[int, List[int]] = (0, [])
            for callee in self.callees(at):
                if callee in under or ASSERTS.search(self.functions[callee].key) or not follow(callee):
                    continue
                found = walk(callee)
                if found[0] > most[0]:
                    most = found
            under.pop()
            known[at] = (self.functions[at].frame + most[0], [at, *most[1]])
            return known[at]

        return walk(address)

    def reached(self, address: int, follow=lambda address: True) -> Set[int]:
        seen, todo = set(), [address]
        while todo:
            at = todo.pop()
            if at in seen:
                continue
            seen.add(at)
            todo += [c for c in self.callees(at) if not ASSERTS.search(self.functions[c].key) and follow(c)]
        return seen

    def unresolved(self, addresses: Iterable[int]) -> List[str]:
        """Of these functions, those that call through a pointer nothing tells the end of"""
        return sorted({self.functions[at].key for at in addresses
                       if self.functions[at].indirect and not self.linked.get(at)})

    @functools.cached_property
    def start_up(self) -> int:
        """Stack in use when main() is called: the frames from the reset handler down to it"""
        mains = self.by_key.get("main", set())
        best = {self.reset: self.functions[self.reset].frame}
        todo = [self.reset]
        while todo:
            at = todo.pop(0)
            for callee in self.callees(at):
                if callee in mains:
                    return best[at]
                if callee not in best:
                    best[callee] = best[at] + self.functions[callee].frame
                    todo.append(callee)
        return 0

    @functools.cached_property
    def interrupts(self) -> List[dict]:
        """What handles the interrupts of a run, deepest first: not the faults, nor the handler that
        stands in every vector nobody uses"""
        places = list(self.handlers.values())
        shared = {at for at in places if places.count(at) > 2}
        found = []
        for number, at in sorted(self.handlers.items()):
            if number in SYSTEM_VECTORS or at in shared or any(entry["address"] == at for entry in found):
                continue
            size, chain = self.deepest(at)
            if not self.functions[at].frame and not self.callees(at) and self.functions[at].size <= 4:
                continue  # an empty one
            found.append({"address": at, "name": self.functions[at].key, "bytes": size + self.exception_frame,
                          "chain": [self.functions[c].key for c in chain],
                          "not_followed": self.unresolved(self.reached(at))})
        return sorted(found, key=lambda entry: (-entry["bytes"], entry["name"]))

    @functools.cached_property
    def exception_frame(self) -> int:
        # vpush, or registers of the unit saved by the processor: only programs built for one have it
        raw = next((s for s in self.elf.sections if s.name == ".ARM.attributes"), None)
        fpu = raw is not None and _has_fpu(self.elf.data[raw.offset:raw.offset + raw.size])
        return (EXCEPTION_FRAME_FPU if fpu else EXCEPTION_FRAME) + EXCEPTION_ALIGN

    def interrupt_need(self, levels: int = 1) -> int:
        """Stack to keep for interrupts, when `levels` of them can interrupt one another"""
        return sum(entry["bytes"] for entry in self.interrupts[:levels])

    @functools.cached_property
    def assert_need(self) -> int:
        """The most an assert that fails takes, from where it is called"""
        places = [at for key, found in self.by_key.items() if re.search(r"(^|::)SwAssert$|^__assert_func$", key)
                  for at in found]
        if not places:
            return 0
        known: Dict[int, int] = {}

        def walk(at: int, under: Tuple[int, ...]) -> int:
            if at not in known:
                known[at] = self.functions[at].frame + max(
                    (walk(c, (*under, at)) for c in self.callees(at) if c not in under and c != at), default=0)
            return known[at]

        return max(walk(at, ()) for at in places)

    def summary(self, levels: int = 1) -> dict:
        interrupts = [{k: v for k, v in entry.items() if k != "address"} for entry in self.interrupts]
        return {
            "elf": str(self.path),
            "ram": self.ram,
            "static": self.static_used,
            "stack_reserved": self.reserved,
            "left": self.budget,
            "heap": {"used": self.uses_heap, **({"reserved": self.heap_size} if self.heap_size else {})},
            "sections": [{"name": s.name, "size": s.size} for s in self.sections],
            "largest": [{"name": o.name, "size": o.size} for o in self.largest()],
            "interrupts": {"bytes": self.interrupt_need(levels), "levels": levels, "handlers": interrupts},
            "assert_bytes": self.assert_need,
            "variable_frames": sorted({f.key for f in self.functions.values() if f.variable}),
        }


def _plain_immediate(first: int, second: int) -> int:
    return ((first >> 10) & 1) << 11 | ((second >> 12) & 7) << 8 | (second & 0xFF)


def _modified_immediate(first: int, second: int) -> int:
    value = _plain_immediate(first, second)
    low = value & 0xFF
    if value >> 10 == 0:
        return [low, low << 16 | low, low << 24 | low << 8, low * 0x01010101][(value >> 8) & 3]
    turn = value >> 7
    low |= 0x80
    return (low >> turn | low << (32 - turn)) & 0xFFFFFFFF


def _has_fpu(attributes: bytes) -> bool:
    """Tag_FP_arch of the build attributes (ARM IHI 0045): the program was built for a floating point unit"""
    at = attributes.find(b"aeabi\0")
    if at < 0:
        return False
    at += 6 + 5  # the tag of the file's attributes and their length

    def number() -> int:
        nonlocal at
        value, shift = 0, 0
        while at < len(attributes):
            byte = attributes[at]
            at += 1
            value |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                break
        return value

    while at < len(attributes):
        tag = number()
        if tag in (4, 5, 67) or (tag > 32 and tag % 2):  # a string
            at = attributes.index(b"\0", at) + 1 if b"\0" in attributes[at:] else len(attributes)
        elif tag == 32:
            number()
            at = attributes.index(b"\0", at) + 1 if b"\0" in attributes[at:] else len(attributes)
        else:
            value = number()
            if tag == 10:
                return value != 0
    return False


# ----------------------------------------------------------------------
# What a simulated deployment's functions take on the chip
# ----------------------------------------------------------------------

#: Flags of a line of the table (Wsts/Core/Memory.cpp)
FLIGHT, DRIVER, MAIN, OURS, COMPONENT = 1, 2, 4, 8, 16


@dataclass
class Table:
    lines: List[Tuple[int, int, int, int, str]]  # offset in the executable, frame, extra, flags, name
    missing: List[str]  # components of the simulation that the program file has nothing of
    not_followed: List[str]  # functions of replaced drivers that call through a pointer
    matched: int


def _their_name(name: str, ports: Dict[str, str]) -> str:
    """The name in a flight driver of a function of its surrogate, whose ports may be called otherwise"""
    for mine, theirs in ports.items():
        name = re.sub(rf"^(m_p_)?{re.escape(mine)}(?=_)", lambda m: (m[1] or "") + theirs, name)
    return name


def table(image: Image, binary: Path, substitutions: Iterable[dict]) -> Table:
    """For each function of the simulation's executable, what it takes on the chip"""
    host = Elf(binary)
    symbols = [s for s in host.symbols if s.kind == 2 and s.section]
    keys = keys_of([s.name for s in symbols])
    on_host = {key for key in keys if not key.startswith(LIBRARY)}
    # Surrogate class -> the flight classes it stands in for, each with the names of its ports there
    replaced: Dict[str, List[Tuple[str, Dict[str, str]]]] = {}
    for entry in substitutions:
        surrogate, flight = (entry[k].replace(".", "::") for k in ("surrogate", "flight_component"))
        ports = {mine: theirs for theirs, mine in (entry.get("ports") or {}).items() if mine}
        if (flight, ports) not in replaced.setdefault(surrogate, []):
            replaced[surrogate].append((flight, ports))
    drivers = {flight for pairs in replaced.values() for flight, _ in pairs}
    components = {key[:-len("ComponentBase")] for key in map(class_of, on_host) if key.endswith("ComponentBase")}
    components |= {key[:-len("ComponentBase")] for key in map(class_of, image.by_key) if key.endswith("ComponentBase")}

    def owner(address: int) -> str:
        name = class_of(image.functions[address].key)
        return name[:-len("ComponentBase")] if name.endswith("ComponentBase") else name

    def is_driver(address: int) -> bool:
        return owner(address) in drivers

    def below_driver(address: int) -> bool:
        """What the run cannot show below a driver: all but the components that do run"""
        return is_driver(address) or owner(address) not in components

    # Functions of drivers that a surrogate has too, which the run therefore does show
    served = set()
    for surrogate, pairs in replaced.items():
        for key in on_host:
            for base in ("", "ComponentBase"):
                if class_of(key) == surrogate + base:
                    served |= {f"{flight}{base}::{_their_name(key[len(surrogate + base) + 2:], ports)}"
                               for flight, ports in pairs}

    def unseen(address: int) -> bool:
        """What the run does not show below a function that does run: the compiler's functions and the C library's,
        and those of drivers that the surrogate has no counterpart of"""
        key = image.functions[address].key
        return key not in on_host and key not in served

    not_followed: Set[str] = set()
    known: Dict[str, Tuple[int, int, int, str]] = {}

    def flight_cost(key: str) -> Tuple[int, int, int]:
        places = image.by_key.get(key)
        if not places:
            return 0, 0, 0
        frame = max(image.functions[at].frame for at in places)
        extra = max((image.deepest(c, unseen)[0] for at in places for c in image.callees(at)
                     if unseen(c) and not ASSERTS.search(image.functions[c].key)), default=0)
        owned = class_of(key)
        owned = owned[:-len("ComponentBase")] if owned.endswith("ComponentBase") else owned
        return frame, extra, FLIGHT | (MAIN if key == "main" else 0) | (COMPONENT if owned in components else 0)

    def driver_cost(surrogate: str, rest: str) -> Tuple[int, int, int, str]:
        """A function of a surrogate, and what the flight driver calls it: `rest` is its name in the class"""
        base = rest.startswith("ComponentBase::")
        name = rest[len("ComponentBase::"):] if base else rest[2:]
        frame = extra = 0
        shown = surrogate + rest
        for flight, ports in replaced[surrogate]:
            theirs = _their_name(name, ports)
            places = image.by_key.get(f"{flight}{'ComponentBase' if base else ''}::{theirs}", set())
            for at in sorted(places):
                shown = image.functions[at].key
                if base:
                    frame = max(frame, image.functions[at].frame)
                    continue
                if not theirs.endswith("_handler") and any(
                        at in image.reached(h, lambda c, f=flight: class_of(image.functions[c].key) == f)
                        for key, found in image.by_key.items() if class_of(key) == flight and key.endswith("_handler")
                        for h in found):
                    continue  # counted with the handler that calls it
                own = image.deepest(at, lambda c, f=flight: class_of(image.functions[c].key) == f)[0]
                whole = image.deepest(at, below_driver)[0]
                frame, extra = max(frame, own), max(extra, whole - own)
                not_followed.update(image.unresolved(image.reached(at, below_driver)))
        return frame, extra, DRIVER | COMPONENT, shown

    lines, matched = [], 0
    for symbol, key in zip(symbols, keys):
        if key not in known:
            of = class_of(key)
            surrogate = next((s for s in (of, of[:-len("ComponentBase")] if of.endswith("ComponentBase") else of)
                              if s in replaced), None)
            known[key] = driver_cost(surrogate, key[len(surrogate):]) if surrogate else \
                (0, 0, OURS, key) if key.lower().startswith("wsts") else \
                (0, 0, 0, key) if key.startswith(LIBRARY) else (*flight_cost(key), key)
        frame, extra, flags, shown = known[key]
        matched += bool(flags & FLIGHT)
        lines.append((symbol.value - host.base, frame, extra, flags, shown))
    ours = ("Wsts::", "WstsAdapted::")
    wanted = {name for name in (key[:-len("ComponentBase")] for key in map(class_of, on_host)
                                if key.endswith("ComponentBase"))
              if not name.startswith((*ours, "Fw::")) and name not in replaced}
    there = {class_of(key) for key in image.by_key}
    missing = sorted(name for name in wanted if name not in there and f"{name}ComponentBase" not in there)
    return Table(lines, missing, sorted(not_followed), matched)


#: Of a simulation whose manifest has `memory`. The simulation's core, its Os and the host's C++ library are left
#: out: nothing of theirs is on the chip, and the core is what is told
COMPILE_OPTIONS = ("-finstrument-functions;"
                   "-finstrument-functions-exclude-file-list=/Wsts/Core/$<COMMA>/Wsts/Os/$<COMMA>/Wsts/VxWorks/"
                   "$<COMMA>/Wsts/Zephyr/$<COMMA>/Wsts/Heap/$<COMMA>/usr/")


def driver_calls(replaced: Iterable[Tuple[str, str]], connections, component_of) -> List[List[str]]:
    """The calls out of drivers that do not run, as pairs of ports of components: what an interrupt handler or a
    driver goes on to is told by the topology. `replaced` are instances with their flight components"""
    flight = dict(replaced)
    calls = set()
    for connection in connections:
        if connection.from_instance in flight:
            into = flight.get(connection.to_instance) or component_of(connection.to_instance)
            if into:
                calls.add((f"{flight[connection.from_instance]}.{connection.from_port}", f"{into}.{connection.to_port}"))
    return [list(call) for call in sorted(calls)]


def report_lines(section: dict) -> List[str]:
    after = {"stop": "the run stops and says where", "report": "the run says so and goes on",
             "reset": "the simulated computer is reset"}[section["on_overflow"]]
    return [f"A run counts what flight software takes of the chip's memory, by the program built for it, `{section['elf']}`"
            + (f", as if the chip had {section['ram']} bytes of RAM" if section.get("ram") else "")
            + f". It warns with less than {section['warn_below']} bytes left; at an overflow {after} (docs/user-guide/memory.md)."]


#: Memory::EXIT_CODE, and what Memory gives as the cause of a reset
EXIT_CODE = 87
OVERFLOW_CAUSE = "out of memory"


def overflow_in(log: str) -> Optional[dict]:
    """The overflow a deployment's log tells of (Memory::check)"""
    found = re.findall(r"^\[WSTS\] memory: overflow at tick (\d+): (\d+) of (\d+) bytes, (\d+) too many\. Calls: (.*?)(?:\. In full: (.*))?$",
                       log, re.MULTILINE)
    if not found:
        return None
    tick, used, left, missing, calls, path = found[-1]
    return {"tick": int(tick), "used": int(used), "left": int(left), "missing": int(missing), "calls": calls, "path": path,
            "message": f"at tick {tick}: it takes {int(used):,} bytes of the {int(left):,} there are for the stack, in {calls}"}


def settings(report: dict, directory: Path) -> Optional[dict]:
    """The `memory` section of a generated deployment, with the path of the program file resolved"""
    section = report.get("memory")
    if not section:
        return None
    return {**section, "elf": Path(directory, section["elf"]).resolve()}


def image_for(section: dict) -> Image:
    return Image(section["elf"], section.get("ram"), [tuple(link) for link in section.get("driver_calls", [])])


def prepare(report: dict, directory: Path, binary: Path, target: Path) -> dict:
    """Write what the simulation needs for its run to `target`. Returns what the summary of the run says
    of the program file: `error`, or `warnings` and the numbers that do not change"""
    section = settings(report, directory)
    target.unlink(missing_ok=True)
    try:
        if not section["elf"].is_file():
            raise WstsError(f"{section['elf']} is not there: build the program for the chip, or correct memory.elf")
        image = image_for(section)
        found = table(image, binary, report.get("substitutions", []))
        if not found.matched:
            raise WstsError(f"{image.path} shares no function with {binary.name}: is it the program of this deployment?")
    except WstsError as error:
        return {"error": str(error)}
    warnings = []
    if found.missing:
        warnings.append(f"{image.path.name} has nothing of {', '.join(found.missing)}, which the simulation runs: it was "
                        "built from other sources, or its linker left them out. What they take is not counted")
    levels = section.get("interrupt_levels", 1)
    interrupts = image.interrupt_need(levels)
    # The executable is newer than its flight sources only if both were built from them; nothing here can tell
    heap = image.uses_heap and not image.heap_size
    lines = [f"# {image.path}", f"budget {image.budget}", f"start {image.start_up}", f"interrupts {interrupts}",
             f"ram {image.ram}", f"static {image.static_used}", f"warn {section.get('warn_below', 0)}",
             f"overflow {section.get('on_overflow', 'stop')}", f"heap {int(heap)}"]
    lines += [f"f {offset:x} {frame} {extra} {flags} {name}" for offset, frame, extra, flags, name in found.lines]
    target.write_text("\n".join(lines) + "\n")
    return {"elf": str(image.path), **({"warnings": warnings} if warnings else {})}


# ----------------------------------------------------------------------
# Text
# ----------------------------------------------------------------------


def describe(summary: dict) -> List[str]:
    def share(size: int) -> str:
        return f"{size:,} bytes"

    heap = summary["heap"]
    what = "the stack" if summary["stack_reserved"] or not heap["used"] else "the stack and the heap"
    lines = [
        f"{Path(summary['elf']).name}: {share(summary['ram'])} of RAM",
        f"  variables: {share(summary['static'])} ({100 * summary['static'] / max(summary['ram'], 1):.0f}%)",
        f"  left for {what}: {share(summary['left'])}"
        + (" (reserved by the linker script)" if summary["stack_reserved"] else ""),
    ]
    if summary["left"] < 0:
        lines.append(f"  does not fit: the variables alone take {share(-summary['left'])} more than there are")
    if heap.get("reserved"):
        lines.append(f"  heap reserved by the linker script: {share(heap['reserved'])}")
    elif not heap["used"]:
        lines.append("  no heap: nothing in the program takes memory from one")
    interrupts = summary["interrupts"]
    if interrupts["handlers"]:
        deepest = interrupts["handlers"][0]
        lines.append(f"  of that, kept for interrupts: {share(interrupts['bytes'])} (the deepest is {deepest['name']}"
                     + (f"; {interrupts['levels']} may interrupt one another" if interrupts["levels"] > 1 else "") + ")")
        unknown = sorted({name for handler in interrupts["handlers"] for name in handler["not_followed"]})
        if unknown:
            lines.append(f"    not followed, since they call through a pointer: {', '.join(unknown[:6])}"
                         + (f" and {len(unknown) - 6} more" if len(unknown) > 6 else ""))
    if summary["assert_bytes"]:
        lines.append(f"  an F Prime assert that fails takes up to {share(summary['assert_bytes'])} of stack more")
    if summary["variable_frames"]:
        lines.append("  frames whose size is known only as they run (counted without that part): "
                     + ", ".join(summary["variable_frames"][:6])
                     + (f" and {len(summary['variable_frames']) - 6} more" if len(summary["variable_frames"]) > 6 else ""))
    if summary["largest"]:
        lines.append("  largest variables:")
        lines += [f"    {entry['size']:>7,}  {entry['name']}" for entry in summary["largest"]]
    return lines


def describe_status(memory: dict, indent: str = "") -> List[str]:
    """What a run says of its memory (`memory` in the bridge's status), as lines"""
    if not memory:
        return []
    line = (f"{indent}memory: at least {memory['least_free']:,} of {memory['left']:,} bytes free; stack {memory['stack']:,}"
            + (f", heap about {memory['heap']:,}" if memory.get("counts_heap") else "")
            + (f", interrupts {memory['interrupts']:,}" if memory.get("interrupts") else ""))
    lines = [line]
    if memory.get("calls"):
        lines.append(f"{indent}  deepest at tick {memory['tick']}: {memory['calls']}")
    full = [q for q in memory.get("queues", []) if q["most"]]
    if full:
        lines.append(f"{indent}  queues, most ever waiting: "
                     + ", ".join(f"{q['name']} {q['most']} of {q['depth']}" for q in full))
    return lines


def memory_cli(args: argparse.Namespace) -> int:
    target = Path(args.target)
    levels = args.interrupt_levels
    if target.is_dir():
        report = target / "wsts-report.json"
        if not report.is_file():
            raise WstsError(f"{target} is not a generated deployment (no wsts-report.json): name its directory, its "
                            "manifest, or the chip's .elf")
        section = settings(json.loads(report.read_text()), target)
        if section is None:
            raise WstsError(f"{target}: its manifest has no `memory` section: add one with the chip's program (elf), or "
                            "name the .elf here (docs/user-guide/memory.md)")
    elif target.suffix in (".yaml", ".yml"):
        from .manifest import load_manifest

        manifest = load_manifest(target)
        if not manifest.memory:
            raise WstsError(f"{target} has no `memory` section: add one with the chip's program (elf), or name the .elf "
                            "here (docs/user-guide/memory.md)")
        section = {**manifest.memory, "elf": (target.resolve().parent / manifest.memory["elf"]).resolve()}
    else:
        section = {"elf": target}
    if args.ram is not None:
        section["ram"] = args.ram
    summary = image_for(section).summary(levels or section.get("interrupt_levels", 1))
    print(json.dumps(summary, indent=2) if args.json else "\n".join(describe(summary)))
    return 0
