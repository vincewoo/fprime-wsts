"""The C++ that `fprime-wsts scaffold` writes for a mirror surrogate.

A flight driver with ports of its own does one of a few things: a transfer on an I2C or SPI bus, bytes over
a UART, the level of a pin, the tick of a timer. What a port is for shows in its name and its signature, so
most of the surrogate can be written: the transfer on the simulated bus, the outcome in the driver's own
status type, delivered on the port and at the moment the driver would, and the public methods that topology
code calls. What cannot be read from the model stays a `TODO` in code that builds.

Nothing here knows a particular project or chip: a type that the host may not have (`Sercom*`) becomes a
template parameter.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from . import fpp

KINDS = ("i2c", "spi", "bytestream", "gpio", "timer", "other")

_KIND_WORDS = {
    "i2c": {"i2c", "iic", "twi", "smbus"},
    "spi": {"spi", "qspi"},
    "bytestream": {"uart", "usart", "serial", "rs422", "rs485", "rs232", "stream", "com"},
    "gpio": {"gpio", "pin", "gpo", "gpi"},
    "timer": {"timer", "tick", "ticker", "rtc", "tc", "tcc", "systick", "clock"},
}
READ = {"read", "receive", "received", "recv", "rx", "in", "get", "fetch", "reply", "response", "incoming", "input", "dst", "dest"}
WRITE = {"write", "written", "send", "transmit", "tx", "out", "put", "command", "outgoing", "output", "src"}
RETURN = {"return", "returned", "release", "released", "free", "recycle", "done", "complete", "completed", "completion",
          "finished", "finish", "transmitted", "sent", "deallocate", "dealloc", "reply", "status", "result"}
GIVE_BACK = {"return", "returned", "release", "released", "free", "recycle", "deallocate", "dealloc", "ack"}
ADDRESS = {"address", "addr", "slave", "peripheral", "target"}
REGISTER = {"register", "reg", "offset", "subaddress"}
CHIP = {"chip", "select", "cs", "device", "slot", "ss"}
SIZE = {"size", "length", "len", "count", "bytes"}
INTEGERS = {"U8", "U16", "U32", "U64", "I8", "I16", "I32", "I64", "FwIndexType", "FwSizeType", "FwSignedSizeType"}
BUFFER = "Fw.Buffer"


def words(name: str) -> List[str]:
    """`uartReceivedReturn` -> uart, received, return; `SPI_WRITE2` -> spi, write2"""
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name.replace("$", "").replace(".", "_"))
    return [w.lower() for w in re.split(r"[_\W]+", name) if w]


def _has(name: str, of: Set[str]) -> bool:
    return bool(of & set(words(name)))


# ----------------------------------------------------------------------
# The flight class: what topology code may use of it
# ----------------------------------------------------------------------


@dataclass
class Method:
    name: str
    returns: str
    params: List[Tuple[str, str, Optional[str]]]  # type, name, default value
    static: bool = False
    const: bool = False


@dataclass
class PublicApi:
    header: Optional[Path] = None
    declarations: List[str] = field(default_factory=list)  # enumerations, structures, constants, as written
    names: Set[str] = field(default_factory=set)  # the types among them
    methods: List[Method] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    includes: List[str] = field(default_factory=list)  # with their <> or ""


def strip_comments(text: str) -> str:
    return re.sub(r'"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*.*?\*/',
                  lambda m: m[0] if m[0][0] == '"' else "\n" * m[0].count("\n") or " ", text, flags=re.S)


def _closing(text: str, opening: int) -> int:
    pairs = {"{": "}", "(": ")"}
    depth, close = 0, pairs[text[opening]]
    for i in range(opening, len(text)):
        if text[i] == text[opening]:
            depth += 1
        elif text[i] == close:
            depth -= 1
            if depth == 0:
                return i
    return len(text)


def _split(text: str, at: str = ",") -> List[str]:
    parts, depth, start = [], 0, 0
    for i, c in enumerate(text):
        if c in "(<{[":
            depth += 1
        elif c in ")>}]":
            depth -= 1
        elif c == at and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    return [p.strip() for p in [*parts, text[start:]] if p.strip()]


def _without_body(text: str) -> str:
    """A function's declaration: up to the brace of its body, not one in a default argument"""
    i = 0
    while i < len(text):
        if text[i] == "(":
            i = _closing(text, i)
        elif text[i] == "{":
            return text[:i].strip()
        i += 1
    return text.strip()


def _statements(body: str) -> List[str]:
    """The members of a class body: each a declaration (with the ; or the {...} that ends it)"""
    found, start, i = [], 0, 0
    while i < len(body):
        label = re.compile(r"\s*(public|protected|private)\s*:(?!:)").match(body, start) if i == start else None
        if label:
            found.append(label.group(1) + ":")
            start = i = label.end()
            continue
        if body[i] == "(":
            i = _closing(body, i)
        elif body[i] == "{":
            i = _closing(body, i)
            head = body[start:i]
            rest = re.match(r"\s*;", body[i + 1:])
            if rest or re.match(r"\s*(?:enum|struct|class|union)\b", head) or "(" in head.split("{")[0]:
                # An enumeration or structure ends at its semicolon (with a member's name perhaps), a function here
                if not rest and "(" not in head.split("{")[0]:
                    i = body.find(";", i)
                elif rest:
                    i += rest.end()
                found.append(body[start:i + 1])
                start = i + 1
        elif body[i] == ";":
            found.append(body[start:i + 1])
            start = i + 1
        i += 1
    return [" ".join(s.split()) if s.count("\n") == 0 else s.strip("\n") for s in found if s.strip(" \n;")]


_TYPE_WORDS = {"int", "char", "bool", "float", "double", "short", "long", "unsigned", "signed", "void", "auto"}


def _parameter(text: str) -> Tuple[str, str, Optional[str]]:
    head, _, default = text.partition("=")
    head = head.strip()
    match = re.match(r"(.*[\s&*>])([A-Za-z_]\w*)\s*(\[[^\]]*\])?$", head, re.S)
    if match and match.group(2) not in _TYPE_WORDS and match.group(1).strip() not in ("const", "struct", "enum"):
        return " ".join((match.group(1) + ("*" if match.group(3) else "")).split()), match.group(2), default.strip() or None
    return " ".join(head.split()), "", default.strip() or None


def read_api(header: Path, class_name: str) -> PublicApi:
    """What is public in the class of a flight component, read from its header as text"""
    api = PublicApi(header)
    raw = strip_comments(header.read_text(errors="replace"))
    api.includes = re.findall(r'^\s*#\s*include\s*(<[^>]+>|"[^"]+")', raw, re.M)
    text = re.sub(r"^\s*#(?:[^\n]*\\\n)*[^\n]*$", "", raw, flags=re.M)
    match = re.search(rf"\bclass\s+{re.escape(class_name)}\b[^;{{]*\{{", text)
    if match is None:
        api.header = None
        return api
    access = "private"
    for statement in _statements(text[match.end():_closing(text, match.end() - 1)]):
        if statement in ("public:", "protected:", "private:"):
            access = statement[:-1]
            continue
        if access != "public":
            continue
        flat = " ".join(statement.split())
        kind = re.match(r"(enum(?: class| struct)?|struct|class|union|using|typedef|static constexpr|static const|constexpr static)\b", flat)
        if kind and not re.match(r"static const(?:expr)?\s[^=;{]*\(", flat):
            if flat.endswith("}"):
                flat, statement = flat + ";", statement + ";"
            api.declarations.append(statement)
            name = re.match(r"(?:enum(?: class| struct)?|struct|class|union|using)\s+(\w+)", flat)
            if name:
                api.names.add(name.group(1))
            continue
        head = _without_body(flat)
        if re.match(r"(friend|template|public|~|virtual ~)", head) or re.search(r"=\s*(delete|default)\s*;?$", head) \
                or re.search(r"\boperator\b", head):
            if head.startswith("template"):
                api.skipped.append(head.rstrip(";"))
            continue
        function = re.match(r"((?:(?:static|virtual|inline|explicit|constexpr|\[\[\w+\]\])\s+)*)([^()]*?[\s&*>])?(~?\w+)\s*\(", head)
        if not function:
            api.skipped.append(head.rstrip(";"))  # a public data member
            continue
        name = function.group(3)
        if name in (class_name, "init") or name.endswith(("_handler", "_cmdHandler")) or name.startswith("wsts"):
            continue
        opening = function.end() - 1
        closing = _closing(head, opening)
        api.methods.append(Method(
            name, " ".join((function.group(2) or "void").split()),
            [_parameter(p) for p in _split(head[opening + 1:closing]) if p != "void"],
            "static" in function.group(1).split(), bool(re.match(r"\s*const\b", head[closing + 1:]))))
    return api


# ----------------------------------------------------------------------
# Handlers, as fpp-to-cpp writes them
# ----------------------------------------------------------------------


@dataclass
class Handler:
    name: str  # with _handler, _cmdHandler
    returns: str
    params: List[Tuple[str, str]]  # C++ type, name
    body: str

    @property
    def port(self) -> Optional[str]:
        return self.name[:-len("_handler")] if self.name.endswith("_handler") else None

    @property
    def signature(self) -> str:
        return ", ".join(f"{t} {n}" for t, n in self.params)


def read_handlers(template: str) -> List[Handler]:
    """The functions of an implementation template (`fpp-to-cpp -t`) that have to be written"""
    found = []
    text = strip_comments(template)
    for match in re.finditer(r"^\s*([\w:]+(?:<[^\n]*>)?(?:\s*[&*])?)\s+\w+\s*::\s*(\w+)\s*\(([^)]*)\)\s*(?:const\s*)?\{(.*?)\n\s*\}",
                             text, re.M | re.S):
        returns, name, params, body = match.groups()
        found.append(Handler(name, returns, [_parameter(p)[:2] for p in _split(params)],
                             "\n".join(line.strip() for line in body.splitlines() if line.strip())))
    return found


# ----------------------------------------------------------------------
# Statuses
# ----------------------------------------------------------------------


@dataclass
class Status:
    """How a type says that something went well"""
    cpp: str
    ok: str
    failed: str
    no_answer: str = ""  # nothing acknowledged the address of an I2C transfer
    guessed: bool = False

    def expression(self, error: str, i2c: bool = False) -> str:
        if i2c and self.no_answer and self.no_answer != self.failed:
            return f"({error} == 0) ? {self.ok} : ({error} == 1) ? {self.no_answer} : {self.failed}"
        return f"({error} == 0) ? {self.ok} : {self.failed}"


_GOOD = re.compile(r"(^|_)(OK|SUCCESS|SUCCEEDED|DONE|COMPLETE|COMPLETED|PASS|GOOD|NO_ERROR|NO_ERR|NONE|VALID)($|_)")
_BAD = re.compile(r"ERR|FAIL|FAULT|BAD|INVALID|ABORT")
_NACK = re.compile(r"NACK|NO_ACK|NOT_ACK|ADDR|NO_DEV|NO_ANSWER|NO_RESP")


def status_of(constants: List[str], cpp: str) -> Optional[Status]:
    """Which enumerator says that a transfer went well, and which that it did not"""
    if len(constants) < 2:
        return None
    upper = {c: re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", c).upper() for c in constants}
    good = [c for c in constants if _GOOD.search(upper[c]) and not _BAD.search(upper[c].replace("NO_ERR", ""))]
    rest = [c for c in constants if c not in good[:1]]
    bad = [c for c in rest if re.search(r"OTHER|UNKNOWN|GENERIC", upper[c]) and _BAD.search(upper[c])] \
        or [c for c in rest if _BAD.search(upper[c]) and not _NACK.search(upper[c])] or [c for c in rest if _BAD.search(upper[c])]
    if not good and not bad:
        return None
    ok = (good or [c for c in constants if c not in bad])[0]
    failed = (bad or [c for c in rest if c != ok] or [ok])[0]
    nack = next((c for c in rest if _NACK.search(upper[c])), "")
    return Status(cpp, f"{cpp}::{ok}", f"{cpp}::{failed}", f"{cpp}::{nack}" if nack else "", not (good and bad))


class Types:
    """FPP types in C++: how they are written, and what the constants of an enumeration are"""

    def __init__(self, model: fpp.Model, located: Dict[Tuple[str, str], Path]):
        self.model = model
        self.located = located

    def qualified(self, name: str, scope: str) -> str:
        """The full name of a type that is written in the module (or component) `scope`"""
        parts = scope.split(".") if scope else []
        for depth in range(len(parts), -1, -1):
            candidate = ".".join([*parts[:depth], name])
            if ("type", candidate) in self.located:
                return candidate
        return name

    def cpp(self, name: str) -> str:
        parent, _, base = name.rpartition(".")
        if ("component", parent) in self.located:  # defined in a component: Module::Component_Type
            return parent.replace(".", "::") + "_" + base
        return name.replace(".", "::")

    def constants(self, name: str) -> List[str]:
        path = self.located.get(("type", name))
        if path is None:
            return []
        text = re.sub(r"#[^\n]*|@[^\n]*", "", path.read_text(errors="replace"))
        match = re.search(rf"\benum\s+\$?{re.escape(name.rpartition('.')[2])}\b[^{{\n]*\{{(.*?)\}}", text, re.S)
        if not match:
            return []
        return [m for part in re.split(r"[\n,]", match.group(1)) for m in re.findall(r"^\s*\$?([A-Za-z_]\w*)", part)]

    def status(self, name: Optional[str], scope: str) -> Optional[Status]:
        if name is None:
            return None
        if name == "bool":
            return Status("bool", "true", "false")
        full = self.qualified(name, scope)
        return status_of(self.constants(full), self.cpp(full))


# ----------------------------------------------------------------------
# What the ports are for
# ----------------------------------------------------------------------


@dataclass
class Param:
    name: str
    type: str  # FPP, qualified
    by_ref: bool


@dataclass
class PortUse:
    name: str
    size: int
    params: List[Param]
    returns: Optional[str]  # FPP, qualified
    scope: str
    type: str

    @property
    def buffers(self) -> List[Param]:
        return [p for p in self.params if p.type == BUFFER]


@dataclass
class Rendered:
    kind: str
    hpp: str
    cpp: str
    todo: List[str]
    needs_bind: bool = True  # False: nothing in wstsBind() is needed (a timer whose rate flight code gives)


def infer_kind(component: str, inputs: List[PortUse], outputs: List[PortUse]) -> str:
    """What a driver drives, from its name, then from the names of its ports and their types"""
    def named(text: str) -> Optional[str]:
        # I2c and Rs485 are one word each, however they are written
        found = words(re.sub(r"(?i)i2c", "_iic_", re.sub(r"(?i)rs-?(232|422|485)", r"_rs\1_", text)))
        return next((kind for kind in KINDS[:-1] if any(w in _KIND_WORDS[kind] for w in found)), None)

    ports = [*inputs, *outputs]
    kind = named(component.rpartition(".")[2])
    if kind is None and any(p.type == "Svc.Cycle" for p in outputs) and not any(p.buffers for p in ports):
        kind = "timer"
    return kind or named(" ".join(p.name for p in ports)) or named(" ".join(p.type for p in ports)) or (
        # Bytes in and out, and nothing that says where to: a radio, a link
        "bytestream" if any(p.buffers and _has(p.name, READ - {"in", "out"}) for p in outputs)
        and any(p.buffers and _has(p.name, WRITE - {"in", "out"}) for p in inputs) else "other")


class Writer:
    def __init__(self, original: str, new_name: str, kind: Optional[str], component: fpp.Component, model: fpp.Model,
                 located: Dict[Tuple[str, str], Path], handlers: List[Handler], api: PublicApi, header_include: str,
                 found_header: Callable[[str], bool]):
        self.original = original
        self.module, _, self.base = new_name.rpartition(".")
        self.component = component
        self.types = Types(model, located)
        self.handlers = handlers
        self.api = api
        self.header_include = header_include
        self.found_header = found_header
        self.todo: List[str] = []
        ports = {name: self.use(port, model) for name, port in component.ports.items() if port.special is None}
        self.inputs = [ports[n] for n, p in component.ports.items() if n in ports and p.is_input]
        self.outputs = [ports[n] for n, p in component.ports.items() if n in ports and not p.is_input]
        self.kind = kind or infer_kind(original, self.inputs, self.outputs)
        self.bodies: Dict[str, List[str]] = {}  # input port -> lines
        self.members: List[str] = []
        self.helpers: List[Tuple[str, List[str]]] = []  # declaration without class, lines
        self.includes: Set[str] = {"Wsts/Core/Bus.hpp"}
        self.bind: List[str] = []
        self.unbind = False
        self.binds_timer = False
        self.methods: Dict[str, List[str]] = {}  # flight method -> lines
        self.polls = [p for p in self.inputs if self.is_poll(p)]
        self.outputs_used: Set[str] = set()

    def use(self, port: fpp.Port, model: fpp.Model) -> PortUse:
        definition = model.port_defs.get(port.type or "")
        scope = (port.type or "").rpartition(".")[0]
        params = [Param(n.lstrip("$"), self.types.qualified(t, scope), r) for n, t, r in (definition.params if definition else [])]
        returns = self.types.qualified(definition.returns, scope) if definition and definition.returns else None
        return PortUse(port.name.lstrip("$"), port.size, params, returns, scope, port.type or "serial")

    @staticmethod
    def is_poll(port: PortUse) -> bool:
        """The driver is asked for work: by the main loop, a rate group"""
        if port.type in ("Svc.Sched", "Svc.ActiveSched"):
            return True
        return port.type != "serial" and not port.params and port.returns in (None, "bool") and not _has(
            port.name, {"start", "stop", "reset", "enable", "disable", "init", "abort", "cancel", "flush"})

    # ---- Pieces ----

    def index(self, port: PortUse, given: str = "portNum", of: Optional[PortUse] = None) -> str:
        return given if port.size > 1 and (of is None or of.size == port.size) else "0"

    def default(self, fpp_type: Optional[str]) -> str:
        if fpp_type is None:
            return ""
        if fpp_type == "bool":
            return "false"
        if fpp_type in INTEGERS or fpp_type in ("F32", "F64"):
            return "0"
        return f"{self.types.cpp(fpp_type)}()"

    def send_out(self, port: PortUse, arguments: List[str], index: str = "0", indent: str = "") -> List[str]:
        self.outputs_used.add(port.name)
        return [f"{indent}if (this->isConnected_{port.name}_OutputPort({index})) {{",
                f"{indent}    {'(void)' if port.returns else ''}this->{port.name}_out({', '.join([index, *arguments])});",
                f"{indent}}}"]

    def later(self, captured: List[str], lines: List[str]) -> List[str]:
        """Deliver when the driver would: at its next poll, or from its interrupt"""
        self.includes.add("Wsts/Core/Completions.hpp")
        if self.polls:
            if "Wsts::Completions m_completions;  //!< what poll delivers" not in self.members:
                self.members.append("Wsts::Completions m_completions;  //!< what poll delivers")
            call = "m_completions.later("
        else:
            call = "Wsts::Completions::interrupt("
        return [f"{call}[{', '.join(['this', *captured])}]() mutable {{", *(f"    {line}" for line in lines), "});"]

    def answer(self, port: PortUse, error: str = "error") -> List[str]:
        """Return the outcome of a transfer"""
        lines = []
        for param in port.params:
            status = self.types.status(param.type, port.scope) if param.by_ref and param.type != BUFFER else None
            if status is not None:
                lines.append(f"{param.name} = {f'({error} == 0)' if status.cpp == 'bool' else status.expression(error, self.kind == 'i2c')};")
        return lines + self.returned(port, error)

    def returned(self, port: PortUse, error: str) -> List[str]:
        if port.returns is None:
            return []
        status = self.types.status(port.returns, port.scope)
        if status is None:
            self.todo.append(f"{port.name}: what to return ({port.returns})")
            return [f"return {self.default(port.returns)};  // TODO: what {self.original} returns here"]
        if status.guessed:
            self.todo.append(f"{port.name}: check which {port.returns} means success, and which failure")
        if status.cpp == "bool":
            return [f"return {error} == 0;"]
        return [f"return {status.expression(error, self.kind == 'i2c')};" + (
            "  // TODO: check the names" if status.guessed else "")]

    def completion(self, port: PortUse, out: PortUse, error: str = "error") -> List[str]:
        """Report a transfer on another port"""
        captured: List[str] = []
        before: List[str] = []
        arguments: List[str] = []
        given = {p.name: p for p in port.params}
        for position, param in enumerate(out.params):
            same = given.get(param.name)
            if same is not None and same.type != param.type:
                same = None
            if same is None and param.type == BUFFER and port.buffers:
                nth = [p for p in out.params[:position] if p.type == BUFFER]
                same = next((p for p in port.buffers if (_has(p.name, READ) and _has(param.name, READ))
                             or (_has(p.name, WRITE) and _has(param.name, WRITE))),
                            port.buffers[min(len(nth), len(port.buffers) - 1)])
            if same is None:
                same = next((p for p in port.params if p.type == param.type and param.type != BUFFER
                             and param.type in INTEGERS and set(words(p.name)) & set(words(param.name))), None)
            if same is not None:
                captured.append(same.name)
                arguments.append(same.name)
                continue
            status = self.types.status(param.type, out.scope)
            if status is not None and (param.type != "bool" or not _has(param.name, {"last", "more", "first"})):
                name = param.name if param.name not in given else f"{param.name}Out"
                expression = f"({error} == 0)" if status.cpp == "bool" else status.expression(error, self.kind == "i2c")
                if status.guessed:
                    self.todo.append(f"{out.name}: check which {param.type} means success, and which failure")
                before.append(f"{status.cpp} {name} = {expression};" + ("  // TODO: check the names" if status.guessed else ""))
                captured.append(name)
                arguments.append(name)
            else:
                name = param.name if param.name not in given else f"{param.name}Out"
                self.todo.append(f"{out.name}: its argument {param.name}")
                before.append(f"{self.types.cpp(param.type)} {name}{{}};  // TODO: what the driver reports here")
                captured.append(name)
                arguments.append(name)
        index = self.index(out, of=port)
        if index != "0":
            captured.insert(0, index)
        lines = before + self.later(list(dict.fromkeys(captured)), self.send_out(out, arguments, index))
        if port.returns is not None and not before and self.types.status(port.returns, port.scope):
            # The port's answer is all that says it failed: the buffer is the caller's again, and does not come back twice
            return [f"if ({error} == 0) {{", *(f"    {line}" for line in lines), "}"]
        return lines

    def reports_of(self, port: PortUse, candidates: List[PortUse]) -> Optional[PortUse]:
        """The output on which the driver reports what `port` started"""
        candidates = [o for o in candidates if len(o.buffers) <= max(1, len(port.buffers)) and (
            o.buffers or any(self.types.status(p.type, o.scope) for p in o.params) or _has(o.name, RETURN))]
        if not candidates:
            return None
        starters = [p for p in self.inputs if p.buffers and not _has(p.name, GIVE_BACK)]
        if len(candidates) == 1 and len(starters) <= 1:
            return candidates[0]
        # By the words the names share: write, writeComplete; writeRead, writeReadComplete
        own = words(port.name)
        scored = sorted(((len(set(own) & set(words(o.name))) - 0.5 * len((set(words(o.name)) - RETURN) - set(own)), -i, o)
                         for i, o in enumerate(candidates)), key=lambda s: s[:2], reverse=True)
        if scored[0][0] > 0:
            return scored[0][2]
        return candidates[0] if len(candidates) == 1 else None

    # ---- Transfers: I2C and SPI ----

    def transfer(self, port: PortUse) -> Optional[List[str]]:
        if not port.buffers or _has(port.name, GIVE_BACK):
            return None
        buffers = port.buffers
        write = next((p for p in buffers if _has(p.name, WRITE) and not _has(p.name, READ)), None)
        read = next((p for p in buffers if _has(p.name, READ) and not _has(p.name, WRITE) and p is not write), None)
        in_place = False
        if len(buffers) == 1:
            only = buffers[0]
            reads = _has(port.name, READ - {"in", "out"}) or read is only
            writes = _has(port.name, WRITE - {"in", "out"}) or write is only
            if reads and not writes:
                write, read = None, only
            elif self.kind == "spi" and not (writes and not reads):
                write = read = only
                in_place = True
            else:
                write, read = only, None
        else:
            rest = [p for p in buffers if p not in (write, read)]
            write = write or rest.pop(0)
            read = read or (rest.pop(0) if rest else None)
        lines: List[str] = []
        if self.kind == "i2c":
            address = next((p for p in port.params if _has(p.name, ADDRESS) and p.type != BUFFER), None) \
                or next((p for p in port.params if p.type in INTEGERS and not _has(p.name, REGISTER | SIZE)), None)
        else:
            address = None
        register = next((p for p in port.params if p.type in ("U8", "U16") and _has(p.name, REGISTER) and p is not address), None)
        chip = next((p for p in port.params if p.type != BUFFER and p is not address and _has(p.name, CHIP)), None)
        if write is not None:
            lines.append(f"Wsts::Bytes out({write.name}.getData(), {write.name}.getData() + {write.name}.getSize());")
        elif self.kind == "spi" and read is not None:
            lines.append(f"Wsts::Bytes out({read.name}.getSize(), 0);  // the clock runs for as long as bytes come in")
        else:
            lines.append("Wsts::Bytes out;")
        if register is not None:
            parts = [f"static_cast<std::uint8_t>({register.name} >> 8)"] if register.type == "U16" else []
            parts.append(f"static_cast<std::uint8_t>({register.name})")
            lines.append(f"(void)out.insert(out.begin(), {{{', '.join(parts)}}});  // the register's number goes first")
        lines.append(f"Wsts::Bytes in({read.name}.getSize(), 0);" if read is not None else "Wsts::Bytes in;")
        if self.kind == "i2c":
            if address is None:
                self.todo.append(f"{port.name}: the address of the device")
                lines.append("const U32 address = 0;  // TODO: the address of the device")
                target = "address"
            elif address.type in INTEGERS:
                target = f"static_cast<U32>({address.name})"
            else:
                self.todo.append(f"{port.name}: the 7-bit address of a {address.type}")
                target = f"static_cast<U32>({address.name}.e)"
            lines.append(f"const int error = Wsts::Bus::get().i2cTransact(m_endpoint, {target}, out, in);")
        else:
            if chip is not None and (chip.type in INTEGERS or self.types.constants(chip.type)):
                number = chip.name if chip.type in INTEGERS else f"{chip.name}.e"
                lines.append(f"// A device at {{endpoint}}_<{chip.name}> is this one's alone; the one at the endpoint has all others")
                lines.append(f"const int error = Wsts::Bus::get().spiTransfer(m_endpoint, static_cast<U32>({number}), out, in);")
            else:
                lines.append("const int error = Wsts::Bus::get().spiTransfer(m_endpoint, out, in);")
        if read is not None:
            self.includes |= {"algorithm"}
            lines.append(f"(void)std::copy_n(in.begin(), std::min<std::size_t>(in.size(), {read.name}.getSize()), {read.name}.getData());"
                         + ("  // what came in takes the place of what went out" if in_place else ""))
        out = self.reports_of(port, [o for o in self.outputs if not _has(o.name, CHIP | {"ready", "log"})])
        if out is not None:
            lines += self.completion(port, out)
        elif port.returns is None:
            self.todo.append(f"{port.name}: report the outcome (error)")
            lines.append("(void)error;  // TODO: report the outcome as the driver does")
        return lines + self.answer(port)

    # ---- A byte stream ----

    def plan_bytestream(self) -> None:
        with_buffer = [o for o in self.outputs if o.buffers]
        allocate = next((o for o in self.outputs if o.type == "Fw.BufferGet"), None)
        returns = [o for o in with_buffer if _has(o.name, RETURN | {"transmitted"}) and not _has(o.name, READ - {"in", "reply"})]
        receives = [o for o in with_buffer if o not in returns and o is not allocate and not _has(o.name, GIVE_BACK)]
        received = next((o for o in receives if _has(o.name, READ)), receives[0] if receives else None)
        given_back = [p for p in self.inputs if p.buffers and _has(p.name, GIVE_BACK)]
        reads: List[PortUse] = []
        for port in self.inputs:
            if not port.buffers or port in given_back:
                continue
            data = port.buffers[0].name
            if _has(port.name, READ - {"in", "out"}) and not _has(port.name, WRITE - {"in", "out"}):
                reads.append(port)
                self.bodies[port.name] = [
                    f"const std::size_t size = m_received.take({data}.getData(), {data}.getSize());",
                    f"{data}.setSize(static_cast<Fw::Buffer::SizeType>(size));  // what has arrived, and no waiting for more",
                    *self.answer(port, "0")]
                continue
            lines = ["// Whether anything is at the other end is not known to a UART: a fault of the simulation is the only error",
                     f"const int error = Wsts::Bus::get().byteStreamSend(m_endpoint, Wsts::Bytes({data}.getData(), "
                     f"{data}.getData() + {data}.getSize()));"]
            back = self.reports_of(port, returns)
            if back is not None:
                lines += self.completion(port, back)
            answer = self.answer(port)
            if back is None and not answer:
                lines.append("(void)error;")
            self.bodies[port.name] = lines + answer
        ready = next((o for o in self.outputs if not o.params and _has(o.name, {"ready", "connected"})), None)
        starts = next((m for word in ("start", "open", "enable", "begin") for m in self.api.methods
                       if words(m.name)[0] == word and not m.static and not m.const), None)
        if ready is not None and starts is not None:
            # Svc.ComStub, for one, sends nothing before its driver has said that it is ready
            self.methods[starts.name] = self.send_out(ready, [])
        if received is None and not reads:
            return
        self.includes.add("Wsts/Core/Completions.hpp")
        self.members.append("Wsts::ReceivedBytes m_received;  //!< from the bus, not handed on yet")
        self.unbind = True
        if received is None:
            self.bind.append("Wsts::Bus::get().bindByteStream(m_endpoint, [this](const Wsts::Bytes& data) { m_received.push(data); });")
            return
        self.bind += ["Wsts::Bus::get().bindByteStream(m_endpoint, [this](const Wsts::Bytes& data) {", "    m_received.push(data);"]
        if not self.polls:
            self.bind.append("    Wsts::Completions::interrupt([this]() {")
            self.bind += ["        while (this->receive()) {", "        }", "    });"]
        self.bind.append("});")
        arguments, before = [], []
        for param in received.params:
            status = self.types.status(param.type, received.scope) if param.type != BUFFER else None
            if param.type == BUFFER:
                arguments.append("buffer")
            elif status is not None:
                before.append(f"{status.cpp} {param.name} = {status.ok};")
                arguments.append(param.name)
            elif param.type in INTEGERS and _has(param.name, SIZE):
                before.append(f"{param.type} {param.name} = static_cast<{param.type}>(size);")
                arguments.append(param.name)
            else:
                self.todo.append(f"{received.name}: its argument {param.name}")
                before.append(f"{self.types.cpp(param.type)} {param.name}{{}};  // TODO: what the driver reports here")
                arguments.append(param.name)
        self.outputs_used.add(received.name)
        if allocate is not None and allocate.returns == BUFFER:
            self.outputs_used.add(allocate.name)
            size = f"static_cast<{allocate.params[0].type}>(READ_SIZE)" if allocate.params else ""
            more = ["Fw::Buffer buffer = this->" + f"{allocate.name}_out({', '.join(['0', size] if size else ['0'])});",
                    "if (!buffer.isValid()) {", "    return false;  // the bytes stay until there is one", "}",
                    "const std::size_t size = m_received.take(buffer.getData(), std::min<std::size_t>(buffer.getSize(), READ_SIZE));",
                    "buffer.setSize(static_cast<Fw::Buffer::SizeType>(size));"]
            # An allocation for nothing would have to be given back
            self.helpers.append(("bool receive()", ["if (m_received.empty()) {", "    return false;", "}", *more, *before,
                                                    f"this->{received.name}_out({', '.join(['0', *arguments])});", "return true;"]))
            self.members.append("static constexpr std::size_t READ_SIZE = 256;  //!< TODO: the size of the driver's reads")
            self.includes.add("algorithm")
        else:
            lent = bool(given_back)
            self.members += ["static constexpr std::size_t READ_SIZE = 256;  //!< TODO: the size of the driver's reads",
                             "static constexpr std::size_t READS = 4;  //!< as many may be in flight software's hands at once",
                             "U8 m_data[READS][READ_SIZE] = {};", "std::size_t m_next = 0;"]
            lines = []
            if lent:
                self.members.append("std::atomic<bool> m_lent[READS] = {};  //!< not given back yet")
                self.includes.add("atomic")
                lines += ["if (m_lent[m_next]) {", "    return false;  // the bytes stay until flight software gives a buffer back", "}"]
            lines += ["const std::size_t size = m_received.take(m_data[m_next], READ_SIZE);", "if (size == 0) {", "    return false;", "}",
                      "Fw::Buffer buffer(m_data[m_next], static_cast<Fw::Buffer::SizeType>(size));"]
            if lent:
                lines.append("m_lent[m_next] = true;")
            lines += ["m_next = (m_next + 1) % READS;", *before]
            lines += [f"if (this->isConnected_{received.name}_OutputPort(0)) {{",
                      f"    this->{received.name}_out({', '.join(['0', *arguments])});", "}", "return true;"]
            self.helpers.append(("bool receive()", lines))
            for port in given_back:
                data = port.buffers[0].name
                self.bodies[port.name] = [
                    "for (std::size_t i = 0; i < READS; i++) {", f"    if ({data}.getData() == m_data[i]) {{",
                    "        m_lent[i] = false;", "    }", "}"] + (
                        [] if port.returns is None else self.answer(port, "0"))

    # ---- A pin ----

    def plan_gpio(self) -> None:
        def is_level(name: str) -> bool:
            return name in ("Fw.Logic", "bool", "Fw.On", "Fw.Enabled")

        def read_as(name: str, level: str) -> str:
            pair = {"Fw.Logic": "Fw::Logic::HIGH : Fw::Logic::LOW", "Fw.On": "Fw::On::ON : Fw::On::OFF",
                    "Fw.Enabled": "Fw::Enabled::ENABLED : Fw::Enabled::DISABLED"}
            return f"{level} ? {pair[name]}" if name in pair else level

        def is_high(param: Param) -> str:
            high = {"Fw.Logic": "Fw::Logic::HIGH", "Fw.On": "Fw::On::ON", "Fw.Enabled": "Fw::Enabled::ENABLED"}
            return f"{param.name} == {high[param.type]}" if param.type in high else param.name

        for port in self.inputs:
            level = next((p for p in port.params if is_level(p.type)), None)
            if level is not None and not level.by_ref:
                lines = [f"const int error = Wsts::Bus::get().gpioWrite(m_endpoint, {is_high(level)});"]
                self.bodies[port.name] = lines + (self.answer(port) or ["(void)error;"])
            elif level is not None:
                lines = ["bool level = false;", "const int error = Wsts::Bus::get().gpioRead(m_endpoint, level);",
                         f"{level.name} = {read_as(level.type, 'level')};"]
                self.bodies[port.name] = lines + (self.answer(port) or ["(void)error;"])
            elif port.returns and is_level(port.returns) and not self.is_poll_only(port):
                self.bodies[port.name] = ["bool level = false;", "(void)Wsts::Bus::get().gpioRead(m_endpoint, level);",
                                          f"return {read_as(port.returns, 'level')};"]
        edges = [o for o in self.outputs if o.type == "Svc.Cycle" or not o.params or any(is_level(p.type) for p in o.params)]
        if edges:
            out = edges[0]
            arguments, before = [], []
            for param in out.params:
                if param.type == "Os.RawTime":
                    before += ["Os::RawTime time;", "(void)time.now();"]
                    self.includes.add("Os/RawTime.hpp")
                    arguments.append("time")
                elif is_level(param.type):
                    before.append(f"{self.types.cpp(param.type)} state = {read_as(param.type, 'level')};")
                    arguments.append("state")
                else:
                    before.append(f"{self.types.cpp(param.type)} {param.name}{{}};  // TODO: what the driver reports here")
                    arguments.append(param.name)
            self.todo.append(f"{out.name}: which edge of the pin raises the interrupt (both do now)")
            self.unbind = True
            self.bind += ["// TODO: the edge that the driver is set up for. Both raise the interrupt here",
                          "Wsts::Bus::get().bindGpio(m_endpoint, [this](bool level) {", "    (void)level;",
                          *(f"    {line}" for line in self.later(["level"], [*before, *self.send_out(out, arguments)])), "});"]

    def is_poll_only(self, port: PortUse) -> bool:
        return port.type in ("Svc.Sched", "Svc.ActiveSched")

    # ---- A timer ----

    def plan_timer(self) -> None:
        self.includes |= {"Wsts/Core/Control.hpp", "Wsts/Core/MainLoop.hpp", "cstdio", "cstdlib", "cstring"}
        ticks = [o for o in self.outputs if o.type == "Svc.Cycle"] or [
            o for o in self.outputs if o.type in ("Svc.Sched",) or not o.params]
        lines: List[str] = []
        for out in ticks:
            if out.type == "Svc.Cycle":
                self.includes.add("Os/RawTime.hpp")
                name = "time" if len(ticks) == 1 else f"{out.name}Time"
                lines += [f"Os::RawTime {name};", f"(void){name}.now();"]
                lines += self.send_out(out, [name])
            else:
                lines += self.send_out(out, ["0" for _ in out.params])
        if not ticks:
            self.todo.append("tick(): what the timer calls")
            lines.append("// TODO: what the timer calls")
        self.helpers.append(("void tick()", lines))
        self.members += ["U64 m_periodNs = 0;", "bool m_fixed = false;  //!< tick_hz of the options wins"]
        if self.polls:
            self.members.append("bool m_fired = false;  //!< the interrupt has come, and no poll since")
        self.bind += ['const char* const hz = std::strstr(options, "tick_hz=");', "if (hz != nullptr) {",
                      "    this->setPeriod(1000000000.0 / std::strtod(hz + 8, nullptr));", "    m_fixed = true;", "}"]
        self.helpers.append(("void setPeriod(F64 nanoseconds)", ["if (!m_fixed && nanoseconds >= 1.0) {", "    m_periodNs = static_cast<U64>(nanoseconds);", "}"]))
        self.helpers.append(("void startTimer()", [
            "if (m_periodNs == 0) {",
            f'    (void)std::fprintf(stderr, "{self.base}: the period of the timer is not known. Set it with options: '
            '\\"tick_hz=<rate>\\" in the surrogate\'s substitute entry\\n");',
            "    std::exit(1);", "}",
            "// Each wait of the main loop for an interrupt (wfi) takes one tick, and this is its interrupt handler",
            "Wsts::MainLoop::get().start(m_periodNs, [this]() { " + ("m_fired = true;" if self.polls else "this->tick();") + " });"]))
        scale = [({"hz", "rate", "freq", "frequency", "ticks"}, "1000000000.0 / static_cast<F64>({0})"),
                 ({"us", "usec", "microseconds", "usecs"}, "1000.0 * static_cast<F64>({0})"),
                 ({"ms", "msec", "milliseconds", "period", "interval", "msecs"}, "1000000.0 * static_cast<F64>({0})")]
        rated, started = [], []
        for method in self.api.methods:
            for type_, name, _ in method.params:
                bare = re.sub(r"\bconst\b|&", "", type_).strip()
                expression = next((e for w, e in scale if _has(name, w)), None)
                if bare == "Fw::TimeInterval":
                    expression = "1.0e9 * {0}.getSeconds() + 1000.0 * {0}.getUSeconds()"
                elif bare not in INTEGERS | {"F32", "F64", "int", "unsigned", "uint8_t", "uint16_t", "uint32_t", "float", "double"}:
                    continue
                if expression and method not in rated:
                    rated.append(method)
                    self.methods[method.name] = [f"this->setPeriod({expression.format(name)});"]
                    if _has(name, {"period", "interval"}) and not _has(name, {"us", "usec", "ms", "msec", "microseconds", "milliseconds"}) \
                            and bare != "Fw::TimeInterval":
                        self.todo.append(f"{method.name}(): the unit of '{name}' (taken as milliseconds)")
            if words(method.name)[0] in ("start", "enable", "begin", "run", "arm") and not method.static:
                started.append(method)
        self.binds_timer = not rated
        if not rated:
            self.todo.append('the rate of the timer: `options: "tick_hz=<rate>"` in the manifest or catalog, or setPeriod() in the class')
        if started:
            for method in started:
                self.methods.setdefault(method.name, []).append("this->startTimer();")
        elif rated:
            self.methods[rated[0].name].append("this->startTimer();")
        else:
            self.bind.append("this->startTimer();")

    # ---- All of it ----

    def render(self) -> Rendered:
        if self.kind in ("i2c", "spi"):
            for port in self.inputs:
                body = self.transfer(port)
                if body is not None:
                    self.bodies[port.name] = body
        elif self.kind == "bytestream":
            self.plan_bytestream()
        elif self.kind == "gpio":
            self.plan_gpio()
        elif self.kind == "timer":
            self.plan_timer()
        for port in self.polls:
            if port.name not in self.bodies:
                self.bodies[port.name] = self.poll_body(port)
        definitions = []
        declarations = []
        for handler in self.handlers:
            body = self.handler_body(handler)
            text = "\n".join(body)
            unused = [n for _, n in handler.params if n and not re.search(rf"\b{re.escape(n)}\b", text)]
            body = [f"(void){n};" for n in unused] + body
            override = " override" if handler.port or handler.name.endswith("_cmdHandler") else ""
            declarations.append(f"{handler.returns} {handler.name}({handler.signature}){override};")
            definitions.append((f"{handler.returns} {self.base}::{handler.name}({handler.signature})", body))
        for output in self.outputs:
            if output.name not in self.outputs_used:
                self.todo.append(f"output port {output.name}: nothing calls it")
        helper_text = []
        for declaration, lines in self.helpers:
            returns, _, rest = declaration.partition(" ")
            declarations.append(declaration + ";")
            helper_text.append((f"{returns} {self.base}::{rest}", lines))
        return Rendered(self.kind, self.header(declarations), self.source(definitions, helper_text), list(dict.fromkeys(self.todo)),
                        self.kind != "timer" or self.binds_timer)

    def poll_body(self, port: PortUse) -> List[str]:
        returns = port.returns == "bool"
        if self.kind == "timer":
            idle = ["Wsts::MainLoop::get().polled();  // a loop that never sleeps would find nothing here for ever"]
            return ["if (!m_fired) {", *(f"    {line}" for line in idle), f"    return{' false' if returns else ''};", "}",
                    "m_fired = false;", "Wsts::MainLoop::get().worked();", "this->tick();", *(["return true;"] if returns else [])]
        calls = []
        if any(member.startswith("Wsts::Completions ") for member in self.members):
            calls.append("m_completions.deliver()")
        if any(declaration == "bool receive()" for declaration, _ in self.helpers):
            calls.append("this->receive()")
        if not calls:
            return ["return false;"] if returns else []
        if not returns:
            return [f"(void){call};" for call in calls]
        return [f"const bool worked = {calls[0]};", *(["return this->receive() || worked;"] if len(calls) > 1 else ["return worked;"])]

    def handler_body(self, handler: Handler) -> List[str]:
        port = next((p for p in self.inputs if p.name == handler.port), None)
        if port is not None and port.name in self.bodies:
            return self.bodies[port.name]
        if port is not None and port.buffers and _has(port.name, GIVE_BACK) and port.returns is None:
            return ["// The surrogate keeps no buffer: there is nothing to do with one that comes back"]
        what = handler.port or handler.name.rpartition("_")[0]
        self.todo.append(f"{what}: what it does")
        if port is None:  # a command: answered as the template of the FPP tools does
            return [f"// TODO: what {what} does", *[line for line in handler.body.splitlines() if not line.startswith("//")]]
        lines = [f"// TODO: what {self.original} does here"]
        if port.returns:
            status = self.types.status(port.returns, port.scope)
            lines.append(f"return {status.ok if status and status.cpp != 'bool' else self.default(port.returns)};")
        return lines

    def known(self, type_: str) -> bool:
        """A type that a host has: not one of the device's headers"""
        bare = " ".join(re.sub(r"\b(?:const|volatile|struct|enum)\b|[&*]", " ", type_).split())
        if bare in INTEGERS | {"F32", "F64", "void", "std::size_t"} or set(bare.split()) <= _TYPE_WORDS \
                or re.fullmatch(r"(?:std::)?u?int(?:8|16|32|64)_t|size_t|Fw\w+Type|Platform\w+Type", bare):
            return True
        first, _, _ = bare.partition("::")
        if first in self.api.names:
            return True
        name = re.sub(r"::(T|t|SerialType)$", "", bare).replace("::", ".")
        if first in ("Fw", "Os", "Svc", "Drv", "std"):
            return True
        module = self.original.rpartition(".")[0]
        return ("type", self.types.qualified(name, module)) in self.types.located

    def method(self, method: Method) -> List[str]:
        body = list(self.methods.get(method.name, []))
        text = " ".join(body)
        templates, params, assertions = [], [], []
        for i, (type_, name, default) in enumerate(method.params):
            used = name and re.search(rf"\b{re.escape(name)}\b", text)
            shown = name if used else f"/*{name}*/" if name else ""
            if self.known(type_):
                params.append(f"{type_} {shown}".rstrip() + (f" = {default}" if default else ""))
            else:
                templates.append(f"typename T{i}" + (" = int" if default else ""))
                params.append(f"const T{i}& /*{type_}{' ' + name if name else ''}*/" + (f" = T{i}()" if default else ""))
        returns = method.returns
        if returns != "void":
            base = re.sub(r"\bconst\b|&", "", returns).strip()
            status = self.types.status(base.replace("::", "."), self.original.rpartition(".")[0])
            if not self.known(returns) or returns.endswith("&"):
                self.todo.append(f"{method.name}(): it returns {returns}")
                return [f"// TODO: {returns} {method.name}(...)"]
            asks = method.const or words(method.name)[0] in ("is", "has", "was")  # busy, failed: no
            body.append(f"return {('false' if asks else 'true') if base == 'bool' else 'nullptr' if base.endswith('*') else status.ok if status else base + '{}'};")
        head = f"{'static ' if method.static else ''}{returns} {method.name}({', '.join(params)}){' const' if method.const else ''}"
        prefix = [f"template <{', '.join(templates)}>"] if templates else []
        if not body:
            return [*prefix, head + " {}"]
        return [*prefix, head + " {", *(f"    {line}" for line in body), "}"]

    def flight_includes(self) -> List[str]:
        """The includes of the flight class's header that its types may need, without its own autocoded one"""
        lines = []
        for include in self.api.includes:
            name = include[1:-1]
            if name.endswith("ComponentAc.hpp"):
                continue
            # The device's: a stand-in is on the include path where the toolkit has one (docs/samd.md)
            lines += [f"#include {include}"] if self.found_header(name) else [
                f"#if __has_include(<{name}>)", f"#include <{name}>", "#endif"]
        return lines

    def header(self, declarations: List[str]) -> str:
        namespace = self.module.replace(".", "::")
        guard = re.sub(r"\W", "_", f"{self.module}_{self.base}_HPP") if self.module else f"{self.base}_HPP"
        headers_only = {"Wsts/Core/Completions.hpp", "atomic"} & self.includes
        lines = [
            "// ======================================================================", f"// \\title  {self.base}.hpp",
            f"// \\brief  Simulation surrogate for {self.original}", "//",
            "// Started by `fprime-wsts scaffold`: yours to change. TODO marks what could not be read from the model.",
            "// ======================================================================",
            f"#ifndef {guard}", f"#define {guard}", "", *(f"#include <{name}>" for name in sorted(headers_only)), "#include <string>", "",
            *self.flight_includes(), f'#include "{self.header_include}/{self.base}ComponentAc.hpp"', ""]
        lines += [f"namespace {namespace} {{", ""] if namespace else []
        lines += [f"class {self.base} final : public {self.base}ComponentBase {{", "  public:",
                  f"    explicit {self.base}(const char* const compName);", f"    ~{self.base}();", "",
                  "    //! Called by the generated set-up, before anything of the flight topology runs",
                  '    void wstsBind(const char* endpoint, const char* options = "");']
        if self.api.declarations or self.api.methods or self.api.skipped:
            lines += ["", f"    // ---- What {self.original} has, so that topology code compiles unchanged ----"]
            for declaration in self.api.declarations:
                lines += [""] + _indented(declaration)
            for method in self.api.methods:
                lines += [""] + [f"    {line}" for line in self.method(method)]
            for skipped in self.api.skipped:
                lines += ["", f"    // TODO, if topology code uses it: {skipped}"]
        lines += ["", "  private:", *(f"    {d}" for d in declarations), "", "    std::string m_endpoint;",
                  *(f"    {m}" for m in self.members), "};", ""]
        lines += [f"}}  // namespace {namespace}", ""] if namespace else []
        return "\n".join(lines + ["#endif", ""])

    def source(self, definitions, helpers) -> str:
        namespace = self.module.replace(".", "::")
        standard = sorted(i for i in self.includes if "/" not in i and i != "atomic")
        own = sorted(i for i in self.includes if "/" in i and i != "Wsts/Core/Completions.hpp")
        lines = [
            "// ======================================================================", f"// \\title  {self.base}.cpp",
            f"// \\brief  Simulation surrogate for {self.original}",
            "// ======================================================================",
            f'#include "{self.header_include}/{self.base}.hpp"', "", *(f"#include <{i}>" for i in standard), *([""] if standard else []),
            *(f"#include <{i}>" for i in own), ""]
        lines += [f"namespace {namespace} {{", ""] if namespace else []
        construct = ["// Registered at construction so that the runtime does not start a tick source of its own",
                     "Wsts::Control::get().registerTickSource();"] if self.kind == "timer" else []
        lines += _function(f"{self.base}::{self.base}(const char* const compName) : {self.base}ComponentBase(compName)", construct)
        lines += _function(f"{self.base}::~{self.base}()", [
            "if (!m_endpoint.empty()) {", "    Wsts::Bus::get().unbind(m_endpoint);", "}"] if self.unbind else [])
        options = [] if any("options" in line for line in self.bind) else ["(void)options;"]
        lines += _function(f"void {self.base}::wstsBind(const char* endpoint, const char* options)",
                           [*options, "m_endpoint = endpoint;", *self.bind])
        for head, body in [*definitions, *helpers]:
            lines += _function(head, body)
        lines += [f"}}  // namespace {namespace}"] if namespace else []
        return "\n".join(lines) + "\n"


def _function(head: str, body: List[str]) -> List[str]:
    return [head + " {}", ""] if not body else [head + " {", *(f"    {line}" for line in body), "}", ""]


def _indented(text: str) -> List[str]:
    lines = [line for line in text.splitlines() if line.strip()]
    common = min((len(line) - len(line.lstrip()) for line in lines[1:]), default=0)
    first = lines[0].strip()
    # The last line of a block is at the level of its first
    return ["    " + first, *("    " + line[common:].rstrip() for line in lines[1:])]
