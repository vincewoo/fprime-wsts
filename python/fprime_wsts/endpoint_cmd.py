"""Commands that name a bus endpoint, written for a deployment: the endpoint as an enumeration of
the deployment's endpoints of the kind the command acts on, so that a GDS offers them as a list.

`Wsts.SimControl`'s `FAULT_SET`, `INJECT_BYTES`, `GPIO_FORCE`, ... take the endpoint's name as
text: a toolkit component is the same in every deployment. The deployment is given a component of
its own, `WstsAdapted.EndpointControl` (instance `wstsEndpoints`, in the block of the set-up
anchor), whose commands are the same actions with the endpoint as an enumeration: recorded,
replayed and reported as `Wsts.SimControl`'s are (a failure is its `ActionFailed` event, and an
`EXECUTION_ERROR` response). The commands for another element of a system (forward.py) take the
same enumerations, of that element's deployment.

One enumeration per kind of endpoint, named after the deployment (the GDS merges the dictionaries
of a system, where two definitions of one type name conflict):

- `<Deployment>FaultTargets`: every endpoint that carries traffic, and `<endpoint>:irq` for the
  interrupts of each register endpoint (FAULT_SET, FAULT_CLEAR);
- `<Deployment>ByteStreams` (INJECT_BYTES, INJECT_TEXT), `<Deployment>PacketEndpoints`
  (INJECT_PACKET), `<Deployment>GpioPins` (GPIO_FORCE), `<Deployment>I2cBuses` (I2C_REG_SET),
  `<Deployment>RegisterBlocks` (REG_SET, IRQ_RAISE);
- `<Deployment>Supplies` (POWER_SET): the supplies of the manifest's `power` section, which are not
  endpoints, but are named by a command as they are.

A command is there only where the deployment has an endpoint it acts on: an enumeration has at
least one constant. `FAULT_CLEAR_ALL` takes the place of `FAULT_CLEAR *`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from . import model_cmd
from .registers import ADAPTED_MODULE

COMPONENT_BASE = "EndpointControl"
COMPONENT = f"{ADAPTED_MODULE}.{COMPONENT_BASE}"
INSTANCE = "wstsEndpoints"
DIRECTORY = f"{ADAPTED_MODULE}/{COMPONENT_BASE}"
#: Offset of the instance's base ID in the block of the set-up anchor (the models' command is at
#: 0x400, their register telemetry at 0x800)
BASE_OFFSET = 0x500

#: The enumerations: (role, suffix of the type name, endpoint kinds it lists, what it lists)
ENUMS = [
    ("fault", "FaultTargets", None, "endpoints that faults can be armed on"),
    ("bytestream", "ByteStreams", {"bytestream"}, "byte stream endpoints"),
    ("packet", "PacketEndpoints", {"packet"}, "packet (SpaceWire) endpoints"),
    ("gpio", "GpioPins", {"gpio"}, "GPIO endpoints"),
    ("i2c", "I2cBuses", {"i2c"}, "I2C endpoints"),
    ("register", "RegisterBlocks", {"register"}, "register endpoints"),
    ("power", "Supplies", set(), "supplies"),
]

#: Commands that name an endpoint: (name, opcode, role of the endpoint's enumeration or None, the
#: other FPP parameters, description, C++ that builds the action from `endpointName` and the rest).
#: Opcodes are those of the commands for another element (forward.py), which adds MODEL_SET (0x00),
#: SIM_PAUSE (0x09), SIM_RESUME (0x0A), SIM_REBOOT (0x0D), FILE_CORRUPT (0x0F) and FILE_TRUNCATE (0x10).
COMMANDS = [
    ("FAULT_SET", 0x01, "fault",
     "kind: Wsts.SimFaultKind, direction: Wsts.SimFaultDir, arg: U32, count: U32, ticks: U32",
     "Arm a fault on an endpoint (as wstsControl.FAULT_SET)",
     ['action.set("op", "fault_set").set("endpoint", endpointName);',
      'action.set("kind", Wsts::faultKindName(static_cast<Wsts::FaultKind>(kind.e)));',
      'action.set("dir", Wsts::faultDirName(static_cast<Wsts::FaultDir>(direction.e)));',
      'action.setNum("arg", arg).setNum("count", count).setNum("ticks", ticks);']),
    ("FAULT_CLEAR", 0x02, "fault", "", "Remove the faults on an endpoint",
     ['action.set("op", "fault_clear").set("endpoint", endpointName);']),
    ("INJECT_BYTES", 0x03, "bytestream", "data: string size 200",
     "Bytes, in hex, to flight software as if from the device",
     ['action.set("op", "inject_bytes").set("endpoint", endpointName).set("data", data.toChar());']),
    ("INJECT_TEXT", 0x04, "bytestream", "$text: string size 200", "Text to flight software as if from the device",
     ['action.set("op", "inject_bytes").set("endpoint", endpointName).set("text", text.toChar());']),
    ("GPIO_FORCE", 0x05, "gpio", "level: Fw.Logic", "Drive a GPIO input",
     ['action.set("op", "gpio_force").set("endpoint", endpointName);',
      'action.setBool("level", level == Fw::Logic::HIGH);']),
    ("I2C_REG_SET", 0x06, "i2c", "addr: U32, $reg: U8, value: U8", "Set a register of a simulated I2C device",
     ['action.set("op", "i2c_reg_set").set("endpoint", endpointName);',
      'action.setNum("addr", addr).setNum("reg", reg).setNum("value", value);']),
    ("REG_SET", 0x07, "register", "offset: U64, value: U64", "Set a register of a simulated register block",
     ['action.set("op", "reg_set").set("endpoint", endpointName);',
      'action.setHex("offset", offset).setHex("value", value);']),
    ("IRQ_RAISE", 0x08, "register", "number: U32", "Raise an interrupt of a simulated register block",
     ['action.set("op", "irq_raise").set("endpoint", endpointName).setNum("number", number);']),
    ("INJECT_PACKET", 0x0B, "packet", "data: string size 200",
     "A packet, in hex, to flight software as if from the network",
     ['action.set("op", "inject_packet").set("endpoint", endpointName).set("data", data.toChar());']),
    ("FAULT_CLEAR_ALL", 0x0C, None, "", "Remove every fault",
     ['action.set("op", "fault_clear").set("endpoint", "*");']),
    ("POWER_SET", 0x0E, "power", "$state: Wsts.SimPowerState", "Switch a supply, whatever the pin that switches it says",
     ['action.set("op", "power_set").set("supply", supplyName);',
      'action.set("state", (state.e == Wsts::SimPowerState::ON) ? "on"',
      '                    : (state.e == Wsts::SimPowerState::OFF) ? "off"',
      '                                                            : "auto");']),
]


def argument(role: str) -> str:
    """The parameter that names what a command of this role acts on"""
    return "supply" if role == "power" else "endpoint"

#: C++ types of the FPP parameter types, as a handler takes them
CPP_PARAM = {
    "string": "const Fw::CmdStringArg&", "U8": "U8", "U32": "U32", "U64": "U64", "I32": "I32",
}


@dataclass
class Enum:
    name: str  # the type's name in WstsAdapted
    what: str  # what it lists, for its comment
    constants: List[str] = field(default_factory=list)  # C++ names of the constants, in order
    targets: List[str] = field(default_factory=list)  # the endpoint (or <endpoint>:irq) each names


@dataclass
class Plan:
    deployment: str
    enums: Dict[str, Enum] = field(default_factory=dict)  # by role; only those with constants

    def __bool__(self) -> bool:
        return bool(self.enums)

    def commands(self) -> List[tuple]:
        """(name, opcode, role, FPP parameters, description, C++) of the commands there is an
        endpoint for, with the endpoint as the first parameter"""
        found = []
        for name, opcode, role, params, description, cpp in COMMANDS:
            if role is None:
                if self.enums:
                    found.append((name, opcode, role, params, description, cpp))
                continue
            enum = self.enums.get(role)
            if enum is None:
                continue
            first = f"{argument(role)}: {enum.name}"
            found.append((name, opcode, role, f"{first}, {params}" if params else first, description, cpp))
        return found

    def definitions(self) -> Dict[str, List[str]]:
        """Each enumeration's name and what its constants name (to tell two definitions apart)"""
        return {enum.name: enum.targets for enum in self.enums.values()}


def type_prefix(deployment: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", deployment)


def plan(deployment: str, endpoints: Dict[str, str], supplies: Iterable[str] = ()) -> Plan:
    """The enumerations of a deployment's endpoints (name -> kind: bytestream, packet, gpio, i2c,
    spi, register, other) and of its supplies. Raises ValueError when two would have the same constant."""
    found = Plan(deployment)
    prefix = type_prefix(deployment)
    for role, suffix, kinds, what in ENUMS:
        if kinds is None:
            targets = []
            for name in sorted(endpoints):
                targets.append(name)
                if endpoints[name] == "register":
                    targets.append(f"{name}:irq")
        elif role == "power":
            targets = sorted(supplies)
        else:
            targets = sorted(name for name, kind in endpoints.items() if kind in kinds)
        if not targets:
            continue
        enum = Enum(f"{prefix}{suffix}", what)
        seen: Dict[str, str] = {}
        for target in targets:
            cpp = model_cmd.constant(target)
            if cpp in seen:
                raise ValueError(f"{'supplies' if role == 'power' else 'endpoints'} '{seen[cpp]}' and '{target}' would both be {cpp} in {enum.name}: "
                                 "names that differ only in characters other than letters, digits and _ "
                                 "are not told apart")
            seen[cpp] = target
            enum.constants.append(cpp)
            enum.targets.append(target)
        found.enums[role] = enum
    return found


def render_enum(enum: Enum, deployment: str) -> List[str]:
    """The enumeration's definition, in the module (the same text wherever it is defined)"""
    lines = [f"  @ Deployment {deployment}'s {enum.what}, for the commands that name one",
             f"  enum {enum.name} {{"]
    for index, (cpp, target) in enumerate(zip(enum.constants, enum.targets)):
        lines.append(f"    {model_cmd.fpp_name(cpp)} = {index} @< {target}")
    return lines + ["  }"]


def render_command(name: str, opcode: int, params: str, description: str) -> List[str]:
    """A sync command's FPP, one parameter a line"""
    lines = [f"    @ {description}"]
    if params:
        lines.append(f"    sync command {name}(")
        lines += [f"      {p.strip()}" for p in params.split(",")]
        lines.append(f"    ) opcode {opcode:#04x}")
    else:
        lines.append(f"    sync command {name} opcode {opcode:#04x}")
    return lines + [""]


def param_names(params: str) -> List[Tuple[str, str]]:
    """(name, type) of each parameter; a string's type is `string`"""
    out = []
    for part in [p.strip() for p in params.split(",") if p.strip()]:
        name, _, kind = part.partition(":")
        kind = kind.strip()
        kind = "string" if kind.startswith("string") else kind
        out.append((name.strip().lstrip("$"), kind))
    return out


def handler_signature(name: str, params: str) -> str:
    args = []
    for pname, kind in param_names(params):
        cpp = CPP_PARAM.get(kind) or f"WSTS_ADAPTED_ENUM_ARG({kind.replace('.', '::')})"
        args.append(f"{cpp} {pname}")
    return f"void {name}_cmdHandler({', '.join(['FwOpcodeType opCode', 'U32 cmdSeq', *args])}) override"


def lookup(argument: str, names: List[str], variable: str) -> List[str]:
    """C++ that turns an enumeration argument into the name it stands for, `variable`, or answers
    the command with VALIDATION_ERROR"""
    table = ", ".join(model_cmd.cpp_string(n) for n in names)
    return [
        f"static const char* const NAMES[] = {{{table}}};",
        f"const auto index = static_cast<FwSizeType>({argument}.e);",
        f"if (!{argument}.isValid() || index >= sizeof(NAMES) / sizeof(NAMES[0])) {{",
        "    this->cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::VALIDATION_ERROR);",
        "    return;",
        "}",
        f"const char* const {variable} = NAMES[index];",
    ]


def action_lines(found: Plan, role: Optional[str], cpp: List[str]) -> List[str]:
    """C++ of a handler up to the action, built in `action`"""
    lines = lookup(argument(role), found.enums[role].targets, f"{argument(role)}Name") if role else []
    return lines + ["Wsts::JsonObj action;", *cpp]


def render_fpp(found: Plan) -> str:
    lines = [
        "# Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
        "",
        f"module {ADAPTED_MODULE} {{",
        "",
    ]
    for enum in found.enums.values():
        lines += render_enum(enum, found.deployment) + [""]
    lines += [
        "  @ The simulation's commands that name a bus endpoint, which a GDS offers by name. A failure",
        "  @ is reported by the WSTS control component (ActionFailed).",
        f"  passive component {COMPONENT_BASE} {{",
        "",
        "    command recv port cmdIn",
        "    command reg port cmdRegOut",
        "    command resp port cmdResponseOut",
        "",
    ]
    for name, opcode, _, params, description, _ in found.commands():
        lines += render_command(name, opcode, params, description)
    lines += ["  }", "", "}"]
    return "\n".join(lines) + "\n"


ENUM_ARG_MACRO = [
    "// FPP 3.2 passes the enumerations of a command to its handler by value, 3.3 by const reference",
    "// (the module's CMake file says which)",
    "#ifndef WSTS_ADAPTED_ENUM_ARG",
    "#ifdef WSTS_FPP_ENUM_BY_VALUE",
    "#define WSTS_ADAPTED_ENUM_ARG(T) T",
    "#else",
    "#define WSTS_ADAPTED_ENUM_ARG(T) const T&",
    "#endif",
    "#endif",
]


def render_header(found: Plan) -> str:
    guard = f"WSTS_ADAPTED_{COMPONENT_BASE.upper()}_HPP"
    lines = [
        "// Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
        "//",
        "// The simulation's commands that name a bus endpoint (python/fprime_wsts/endpoint_cmd.py).",
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        "#include <string>",
        "",
        "#include <Wsts/Core/Bus.hpp>",
        "#include <Wsts/Core/Control.hpp>",
        "#include <Wsts/Core/Json.hpp>",
        f"#include <{DIRECTORY}/{COMPONENT_BASE}ComponentAc.hpp>",
        "",
        *ENUM_ARG_MACRO,
        "",
        f"namespace {ADAPTED_MODULE} {{",
        "",
        f"class {COMPONENT_BASE} final : public {COMPONENT_BASE}ComponentBase {{",
        "  public:",
        f"    explicit {COMPONENT_BASE}(const char* compName) : {COMPONENT_BASE}ComponentBase(compName) {{}}",
        "",
        "  private:",
        "    //! Apply the action, and answer the command",
        "    void apply(FwOpcodeType opCode, U32 cmdSeq, const Wsts::JsonObj& action) {",
        "        std::string error;",
        "        const bool ok = Wsts::Control::get().exec(action, error);",
        "        this->cmdResponse_out(opCode, cmdSeq, ok ? Fw::CmdResponse::OK : Fw::CmdResponse::EXECUTION_ERROR);",
        "    }",
        "",
    ]
    for name, _, role, params, _, cpp in found.commands():
        lines.append(f"    {handler_signature(name, params)} {{")
        lines += [f"        {line}" for line in action_lines(found, role, cpp)]
        lines += ["        this->apply(opCode, cmdSeq, action);", "    }", ""]
    lines += ["};", "", f"}}  // namespace {ADAPTED_MODULE}", "", "#endif"]
    return "\n".join(lines) + "\n"


def render_cmake() -> str:
    return "\n".join([
        "# Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
        "# FPP before 3.3 passes the enumerations of a command handler by value",
        'get_expected_tool_version("fprime-fpp" WSTS_FPP_VERSION)',
        'string(REGEX REPLACE "^v" "" WSTS_FPP_VERSION "${WSTS_FPP_VERSION}")',
        "",
        "register_fprime_library(",
        "    AUTOCODER_INPUTS",
        f'        "${{CMAKE_CURRENT_LIST_DIR}}/{COMPONENT_BASE}.fpp"',
        "    HEADERS",
        f'        "${{CMAKE_CURRENT_LIST_DIR}}/{COMPONENT_BASE}.hpp"',
        "    DEPENDS",
        "        Wsts_Core",
        "        Wsts_Svc_SimControl",
        ")",
        "",
        "if (WSTS_FPP_VERSION AND WSTS_FPP_VERSION VERSION_LESS 3.3.0)",
        "    target_compile_definitions(${FPRIME_CURRENT_MODULE} PUBLIC WSTS_FPP_ENUM_BY_VALUE)",
        "endif()",
        "",
    ])


def write(found: Plan, overlay: Path) -> Path:
    """Write the module into the overlay. Returns its FPP file."""
    directory = overlay / DIRECTORY
    directory.mkdir(parents=True, exist_ok=True)
    model = directory / f"{COMPONENT_BASE}.fpp"
    model.write_text(render_fpp(found))
    (directory / f"{COMPONENT_BASE}.hpp").write_text(render_header(found))
    (directory / "CMakeLists.txt").write_text(render_cmake())
    return model


def opcodes(found: Plan) -> int:
    return len(found.commands())


def report_enums(found: Plan) -> Dict[str, List[Dict[str, str]]]:
    return {f"{ADAPTED_MODULE}.{enum.name}": [{"constant": c, "endpoint": t} for c, t in zip(enum.constants, enum.targets)]
            for enum in found.enums.values()}


def report(found: Plan, base_id: int) -> Dict[str, object]:
    return {"instance": INSTANCE, "base_id": base_id, "commands": [c[0] for c in found.commands()],
            "enums": report_enums(found)}
