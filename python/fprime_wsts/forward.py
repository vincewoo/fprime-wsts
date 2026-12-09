"""Commands for the simulation of other elements of a system, written into the ground element.

An element left out of the GDS's dictionary (`gds: false`) has no way to the ground in flight:
its `wstsControl` commands cannot reach it, since the GDS talks to the ground element only and
nothing in flight carries them on. The ground element is given a component per such element,
`WstsAdapted.<Element>Element` (instance `wsts<Element>`), whose commands are that element's
actions: `MODEL_SET` with the element's models as an enumeration (model_cmd.py), `FAULT_SET`,
`FAULT_CLEAR`, `INJECT_BYTES`, `INJECT_TEXT`, `GPIO_FORCE`, `I2C_REG_SET`, `REG_SET`,
`IRQ_RAISE`, `SIM_PAUSE` and `SIM_RESUME`, as `wstsControl` has them.

A command is sent to the other element's bridge (`Wsts::ElementClient`, the address from
WSTS_ELEMENT_BRIDGES, which `fprime-wsts run` sets), outside the flight link: nothing is added
to what flight software sends or receives. There it is an action like any client's, applied
between two ticks, recorded and journaled. The command completes when the other element has
answered: `Applied` or `Failed` (with the element's reason) is the ground element's event.

The component also has the element's simulation as telemetry, read from its bridge and published
with `wstsControl`'s, once a second: `Reachable`, `Tick`, `SimSeconds`, `Paused`, `ActiveFaults`,
`LinksUp`, and per bus endpoint `<endpoint>_BytesOut`, `_BytesIn`, `_Errors`, `_Unanswered`. In
real time only: in stepped time what another process has done by the time it is asked depends
on the host, and the ground element's telemetry must be the same in two runs.

The instances are in `wstsControl`'s block, at 0x100 each from its base ID + 0x100 (its own IDs
are below 0x100, its telemetry's from 0x800): seven elements at most.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from . import model_cmd
from .registers import ADAPTED_MODULE

DIRECTORY = f"{ADAPTED_MODULE}/Elements"
FILE_BASE = "Elements"
#: Offset of the first instance's base ID in wstsControl's block, and the room each has
BASE_OFFSET = 0x100
STRIDE = 0x100
MAX_ELEMENTS = 7

#: Commands every element's component has: (name, opcode, FPP parameters, description). MODEL_SET,
#: opcode 0x00, only where the element has models.
COMMANDS = [
    ("FAULT_SET", 0x01, "endpoint: string size 40, kind: Wsts.SimFaultKind, direction: Wsts.SimFaultDir, "
                        "arg: U32, count: U32, ticks: U32",
     "Arm a fault on an endpoint or link of the element (as wstsControl.FAULT_SET)"),
    ("FAULT_CLEAR", 0x02, "endpoint: string size 40", "Remove the element's faults on an endpoint, or every one with *"),
    ("INJECT_BYTES", 0x03, "endpoint: string size 40, data: string size 200",
     "Bytes, in hex, to the element's flight software as if from the device"),
    ("INJECT_TEXT", 0x04, "endpoint: string size 40, $text: string size 200",
     "Text to the element's flight software as if from the device"),
    ("GPIO_FORCE", 0x05, "endpoint: string size 40, level: Fw.Logic", "Drive a GPIO input of the element"),
    ("I2C_REG_SET", 0x06, "endpoint: string size 40, addr: U32, $reg: U8, value: U8",
     "Set a register of a simulated I2C device of the element"),
    ("REG_SET", 0x07, "endpoint: string size 40, offset: U64, value: U64",
     "Set a register of a simulated register block of the element"),
    ("IRQ_RAISE", 0x08, "endpoint: string size 40, number: U32",
     "Raise an interrupt of a simulated register block of the element"),
    ("SIM_PAUSE", 0x09, "", "Pause the element's simulation"),
    ("SIM_RESUME", 0x0A, "", "Resume the element's simulation"),
]

#: The C++ that turns each command's arguments into the action
ACTIONS = {
    "MODEL_SET": ['action.set("op", "model_set").set("model", NAMES[index]).set("key", key.toChar());',
                  'action.set("value", value.toChar());'],
    "FAULT_SET": ['action.set("op", "fault_set").set("endpoint", endpoint.toChar());',
                  'action.set("kind", Wsts::faultKindName(static_cast<Wsts::FaultKind>(kind.e)));',
                  'action.set("dir", Wsts::faultDirName(static_cast<Wsts::FaultDir>(direction.e)));',
                  'action.setNum("arg", arg).setNum("count", count).setNum("ticks", ticks);'],
    "FAULT_CLEAR": ['action.set("op", "fault_clear").set("endpoint", endpoint.toChar());'],
    "INJECT_BYTES": ['action.set("op", "inject_bytes").set("endpoint", endpoint.toChar()).set("data", data.toChar());'],
    "INJECT_TEXT": ['action.set("op", "inject_bytes").set("endpoint", endpoint.toChar()).set("text", text.toChar());'],
    "GPIO_FORCE": ['action.set("op", "gpio_force").set("endpoint", endpoint.toChar());',
                   'action.setBool("level", level == Fw::Logic::HIGH);'],
    "I2C_REG_SET": ['action.set("op", "i2c_reg_set").set("endpoint", endpoint.toChar());',
                    'action.setNum("addr", addr).setNum("reg", reg).setNum("value", value);'],
    "REG_SET": ['action.set("op", "reg_set").set("endpoint", endpoint.toChar());',
                'action.setHex("offset", offset).setHex("value", value);'],
    "IRQ_RAISE": ['action.set("op", "irq_raise").set("endpoint", endpoint.toChar()).setNum("number", number);'],
    "SIM_PAUSE": ['action.set("op", "pause");'],
    "SIM_RESUME": ['action.set("op", "resume");'],
}

#: The element's state, from its bridge's status: (channel, type, status key, description)
STATUS = [
    ("Reachable", "bool", None, "The element's bridge answered the last publication"),
    ("Tick", "U64", "tick", "The element's tick"),
    ("SimSeconds", "F64", "sim_seconds", "The element's simulated time, in seconds"),
    ("Paused", "bool", "paused", "The element's simulation is paused"),
    ("ActiveFaults", "U32", "active_faults", "Faults armed on the element"),
    ("LinksUp", "U32", "links_up", "The element's links that are connected"),
]
#: Per bus endpoint of the element, from its bridge's bus_stats: (suffix, counter, description)
TRAFFIC = [
    ("BytesOut", "bytes_to_device", "Bytes the element's flight software sent, wrote or shifted out"),
    ("BytesIn", "bytes_to_flight", "Bytes the element's flight software received or read back"),
    ("Errors", "errors", "Transactions on the element's endpoint that returned an error status"),
    ("Unanswered", "unanswered", "Transactions on the element's endpoint nothing answered"),
]
#: Channel IDs a component has room for (its block is 0x100)
MAX_CHANNELS = STRIDE

#: C++ types of the FPP parameter types, as a handler takes them
CPP_PARAM = {
    "string": "const Fw::CmdStringArg&", "U8": "U8", "U32": "U32", "U64": "U64",
    "Wsts.SimFaultKind": "WSTS_ADAPTED_ENUM_ARG(Wsts::SimFaultKind)",
    "Wsts.SimFaultDir": "WSTS_ADAPTED_ENUM_ARG(Wsts::SimFaultDir)",
    "Fw.Logic": "WSTS_ADAPTED_ENUM_ARG(Fw::Logic)",
}


@dataclass
class Forward:
    """An element the ground element forwards commands to (set by system.py)"""
    element: str
    deployment: str  # its topology's module: names its models' enumeration
    models: List[str] = field(default_factory=list)  # the names its model_set takes
    endpoints: List[str] = field(default_factory=list)  # its bus endpoints, for their traffic as telemetry


@dataclass
class Planned:
    forward: Forward
    base_id: int
    models: model_cmd.Plan

    @property
    def name(self) -> str:
        return capitalized(self.forward.element)

    @property
    def component_base(self) -> str:
        return f"{self.name}Element"

    @property
    def component(self) -> str:
        return f"{ADAPTED_MODULE}.{self.component_base}"

    @property
    def instance(self) -> str:
        return f"wsts{self.name}"

    def channels(self) -> List[tuple]:
        """(name, type, description, C++ that reads its value from `status` or `traffic`)"""
        found = []
        for name, kind, key, description in STATUS:
            if key is None:
                continue
            read = {"bool": f'status.flag("{key}")', "F64": f'status.real("{key}")'}.get(
                kind, f'static_cast<{kind}>(status.num("{key}"))')
            found.append((name, kind, description, read))
        for endpoint in self.forward.endpoints:
            for suffix, counter, description in TRAFFIC:
                found.append((f"{_identifier(endpoint)}_{suffix}", "U64", f"{description} ({endpoint})",
                              f'static_cast<U64>(traffic.num("bus.{endpoint}.{counter}"))'))
        return found

    def channel_names(self) -> List[str]:
        return ["Reachable"] + [c[0] for c in self.channels()]

    def commands(self) -> List[tuple]:
        """(name, opcode, FPP parameters, description) of each command"""
        found = []
        if self.models:
            found.append(("MODEL_SET", 0x00, f"model: {self.models.enum}, key: string size 40, value: string size 120",
                          "Set a parameter of a device model of the element (model_set)"))
        return found + COMMANDS


def capitalized(element: str) -> str:
    """An element's name as the start of an FPP or C++ name: what is not a letter, digit or _ as
    _, the first letter capital"""
    text = re.sub(r"\W", "_", element)
    if not re.match(r"[A-Za-z]", text):
        text = f"E{text}"
    return text[0].upper() + text[1:]


def _identifier(text: str) -> str:
    name = re.sub(r"\W", "_", text)
    return name if re.match(r"[A-Za-z_]", name) else f"e_{name}"


def plan(forwards: List[Forward], control_base_id: int) -> List[Planned]:
    """Where each element's component goes. Raises ValueError where they cannot all be given one."""
    if len(forwards) > MAX_ELEMENTS:
        raise ValueError(f"{len(forwards)} elements to forward commands to, more than the {MAX_ELEMENTS} the WSTS "
                         "control block of the ground element has room for")
    planned = []
    seen: Dict[str, str] = {}
    for index, forward in enumerate(forwards):
        models = model_cmd.plan(forward.deployment, forward.models)
        item = Planned(forward, control_base_id + BASE_OFFSET + index * STRIDE, models)
        if item.instance in seen:
            raise ValueError(f"elements '{seen[item.instance]}' and '{forward.element}' would both be "
                             f"{item.instance}: element names that differ only in the case of their first letter or "
                             "in characters other than letters, digits and _ are not told apart")
        seen[item.instance] = forward.element
        names = item.channel_names()
        if len(names) > MAX_CHANNELS:
            raise ValueError(f"element '{forward.element}' has {len(forward.endpoints)} bus endpoints: more channels "
                             f"({len(names)}) than its component has room for ({MAX_CHANNELS})")
        twice = sorted({n for n in names if names.count(n) > 1})
        if twice:
            raise ValueError(f"element '{forward.element}': endpoints give channels the same name ({', '.join(twice)})")
        planned.append(item)
    return planned


def opcodes(item: Planned) -> int:
    return len(item.commands())


def _param_names(params: str) -> List[tuple]:
    out = []
    for part in [p.strip() for p in params.split(",") if p.strip()]:
        name, _, kind = part.partition(":")
        kind = kind.strip()
        kind = "string" if kind.startswith("string") else kind
        out.append((name.strip().lstrip("$"), kind))
    return out


def render_fpp(planned: List[Planned], defined_enums: Optional[Dict[str, List[str]]] = None) -> str:
    """The module of every element's component. `defined_enums` are the model enumerations the
    deployment defines already (its own, model_cmd.py), which are not defined again."""
    lines = [
        "# Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
        "",
        f"module {ADAPTED_MODULE} {{",
        "",
    ]
    enums: Dict[str, model_cmd.Plan] = {}
    for item in planned:
        if item.models and item.models.enum not in (defined_enums or {}):
            enums.setdefault(item.models.enum, item.models)
    for found in enums.values():
        lines += model_cmd.render_enum(found) + [""]
    for item in planned:
        element = item.forward.element
        lines += [
            f"  @ The simulation of element {element}, commanded through its bridge: the GDS does not reach it",
            f"  passive component {item.component_base} {{",
            "",
            "    command recv port cmdIn",
            "    command reg port cmdRegOut",
            "    command resp port cmdResponseOut",
            "    event port logOut",
            "    text event port logTextOut",
            "    telemetry port tlmOut",
            "    time get port timeCaller",
            "",
        ]
        for name, opcode, params, description in item.commands():
            lines.append(f"    @ {description}")
            if params:
                lines.append(f"    sync command {name}(")
                parts = [p.strip() for p in params.split(",")]
                lines += [f"      {p}" for p in parts]
                lines.append(f"    ) opcode {opcode:#04x}")
            else:
                lines.append(f"    sync command {name} opcode {opcode:#04x}")
            lines.append("")
        lines += [
            f"    @ A command was applied on element {element}",
            "    event Applied(commandName: string size 40) \\",
            "      severity activity low \\",
            "      id 0x00 \\",
            f'      format "{element}: {{}} applied"',
            "",
            f"    @ Element {element} refused a command, or could not be reached",
            "    event Failed(commandName: string size 40, reason: string size 200) \\",
            "      severity warning high \\",
            "      id 0x01 \\",
            f'      format "{element}: {{}} failed: {{}}"',
            "",
            f"    @ {STATUS[0][3]}",
            f"    telemetry {STATUS[0][0]}: {STATUS[0][1]}",
            "",
        ]
        for name, kind, description, _ in item.channels():
            lines += [f"    @ {description}", f"    telemetry {name}: {kind}", ""]
        lines += [
            "  }",
            "",
        ]
    lines.append("}")
    return "\n".join(lines) + "\n"


def render_header(item: Planned) -> str:
    """The header of one element's component, `<Component>.hpp` (the topology includes it by that name)"""
    cls = item.component_base
    guard = f"WSTS_ADAPTED_{cls.upper()}_HPP"
    lines = [
        "// Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
        "//",
        f"// Commands for the simulation of element {item.forward.element} (python/fprime_wsts/forward.py).",
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        "#include <string>",
        "",
        "#include <Wsts/Core/Bus.hpp>",
        "#include <Wsts/Core/Control.hpp>",
        "#include <Wsts/Core/ElementClient.hpp>",
        "#include <Wsts/Core/Json.hpp>",
        f"#include <{DIRECTORY}/{cls}ComponentAc.hpp>",
        "",
        "// FPP 3.2 passes the enumerations of a command to its handler by value, 3.4 by const reference",
        "// (the module's CMake file says which)",
        "#ifndef WSTS_ADAPTED_ENUM_ARG",
        "#ifdef WSTS_FPP_ENUM_BY_VALUE",
        "#define WSTS_ADAPTED_ENUM_ARG(T) T",
        "#else",
        "#define WSTS_ADAPTED_ENUM_ARG(T) const T&",
        "#endif",
        "#endif",
        "",
        f"namespace {ADAPTED_MODULE} {{",
        "",
        f"//! Commands for element {item.forward.element}, sent to its bridge",
        f"class {cls} final : public {cls}ComponentBase {{",
        "  public:",
        f'    explicit {cls}(const char* compName) : {cls}ComponentBase(compName), m_client("{item.forward.element}") {{}}',
        "",
        "    //! Write the element's simulation as telemetry (Wsts.SimControl, with its own). In real time",
        "    //! only: in stepped time what the element has done by now depends on the host.",
        "    void wstsPublish() {",
        "        if (Wsts::Control::get().stepped()) {",
        "            return;",
        "        }",
        "        Wsts::JsonObj request;",
        "        Wsts::JsonObj status;",
        "        Wsts::JsonObj traffic;",
        "        std::string error;",
        '        request.set("op", "status");',
        "        const bool up = m_client.request(request, status, error, PUBLISH_TIMEOUT_MS);",
        "        this->tlmWrite_Reachable(up);",
        "        if (!up) {",
        "            return;",
        "        }",
        *[f"        this->tlmWrite_{name}({read});" for name, _, _, read in item.channels() if "status." in read],
        *(['        request.set("op", "bus_stats");',
           "        if (m_client.request(request, traffic, error, PUBLISH_TIMEOUT_MS)) {",
           *[f"            this->tlmWrite_{name}({read});" for name, _, _, read in item.channels() if "traffic." in read],
           "        }"] if item.forward.endpoints else []),
        "    }",
        "",
        "  private:",
        "    //! A publication waits this long for each answer: it runs on Wsts.SimControl's thread",
        "    static constexpr unsigned PUBLISH_TIMEOUT_MS = 500;",
        "",
        "    //! Send the action, and answer the command with what the element said",
        "    void forward(FwOpcodeType opCode, U32 cmdSeq, const char* command, const Wsts::JsonObj& action) {",
        "        Wsts::JsonObj answer;",
        "        std::string error;",
        "        if (m_client.request(action, answer, error)) {",
        "            this->log_ACTIVITY_LO_Applied(Fw::LogStringArg(command));",
        "            this->cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK);",
        "        } else {",
        "            this->log_WARNING_HI_Failed(Fw::LogStringArg(command), Fw::LogStringArg(error.c_str()));",
        "            this->cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::EXECUTION_ERROR);",
        "        }",
        "    }",
        "",
    ]
    for name, _, params, _ in item.commands():
        args = []
        for pname, kind in _param_names(params):
            cpp = CPP_PARAM.get(kind) or f"WSTS_ADAPTED_ENUM_ARG({kind.replace('.', '::')})"
            args.append(f"{cpp} {pname}")
        signature = ", ".join(["FwOpcodeType opCode", "U32 cmdSeq", *args])
        lines.append(f"    void {name}_cmdHandler({signature}) override {{")
        if name == "MODEL_SET":
            names = ", ".join(model_cmd.cpp_string(m) for m in item.models.models)
            lines += [
                f"        static const char* const NAMES[] = {{{names}}};",
                "        const auto index = static_cast<FwSizeType>(model.e);",
                "        if (!model.isValid() || index >= sizeof(NAMES) / sizeof(NAMES[0])) {",
                "            this->cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::VALIDATION_ERROR);",
                "            return;",
                "        }",
            ]
        lines.append("        Wsts::JsonObj action;")
        lines += [f"        {line}" for line in ACTIONS[name]]
        lines += [f'        this->forward(opCode, cmdSeq, "{name}", action);', "    }", ""]
    lines += [
        "    Wsts::ElementClient m_client;",
        "};",
        "",
        f"}}  // namespace {ADAPTED_MODULE}",
        "",
        "#endif",
    ]
    return "\n".join(lines) + "\n"


def render_cmake(planned: List[Planned]) -> str:
    return "\n".join([
        "# Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
        "# FPP before 3.4 passes the enumerations of a command handler by value",
        'get_expected_tool_version("fprime-fpp" WSTS_FPP_VERSION)',
        'string(REGEX REPLACE "^v" "" WSTS_FPP_VERSION "${WSTS_FPP_VERSION}")',
        "",
        "register_fprime_library(",
        "    AUTOCODER_INPUTS",
        f'        "${{CMAKE_CURRENT_LIST_DIR}}/{FILE_BASE}.fpp"',
        "    HEADERS",
        *[f'        "${{CMAKE_CURRENT_LIST_DIR}}/{item.component_base}.hpp"' for item in planned],
        "    DEPENDS",
        "        Wsts_Core",
        "        Wsts_Svc_SimControl",
        ")",
        "",
        "if (WSTS_FPP_VERSION AND WSTS_FPP_VERSION VERSION_LESS 3.4.0)",
        "    target_compile_definitions(${FPRIME_CURRENT_MODULE} PUBLIC WSTS_FPP_ENUM_BY_VALUE)",
        "endif()",
        "",
    ])


def write(planned: List[Planned], overlay: Path, defined_enums: Optional[Dict[str, List[str]]] = None) -> Path:
    """Write the module into the overlay. Returns its FPP file."""
    directory = overlay / DIRECTORY
    directory.mkdir(parents=True, exist_ok=True)
    model = directory / f"{FILE_BASE}.fpp"
    model.write_text(render_fpp(planned, defined_enums))
    for item in planned:
        (directory / f"{item.component_base}.hpp").write_text(render_header(item))
    (directory / "CMakeLists.txt").write_text(render_cmake(planned))
    return model


def check_enums(planned: List[Planned], defined_enums: Dict[str, List[str]]) -> Optional[str]:
    """Why the model enumerations cannot all be defined, or None: one name, two lists of models"""
    seen = dict(defined_enums)
    for item in planned:
        if not item.models:
            continue
        held = seen.setdefault(item.models.enum, item.models.models)
        if held != item.models.models:
            return (f"element '{item.forward.element}' has the models {', '.join(item.models.models)} and another "
                    f"element of deployment {item.forward.deployment} has {', '.join(held)}: the ground element "
                    f"can have one {item.models.enum}. Give the elements of one deployment the same models")
    return None


def setup_lines(planned: List[Planned], instance_of) -> List[str]:
    """C++ of the generated set-up that has Wsts.SimControl publish each component.
    `instance_of(instance)` is the instance as C++ names it."""
    if not planned:
        return []
    return ["", "    // The simulation of the elements the GDS does not reach, as telemetry (real time only)",
            *[f"    Wsts::Control::get().addTelemetrySource([] {{ {instance_of(item.instance)}.wstsPublish(); }});"
              for item in planned]]


def report(planned: List[Planned]) -> List[Dict[str, object]]:
    return [{"element": item.forward.element, "instance": item.instance, "component": item.component,
             "base_id": item.base_id, "commands": [c[0] for c in item.commands()],
             "channels": len(item.channel_names()),
             **({"enum": f"{ADAPTED_MODULE}.{item.models.enum}"} if item.models else {})}
            for item in planned]
