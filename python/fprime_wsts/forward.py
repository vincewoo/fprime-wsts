"""Commands for the simulation of other elements of a system, written into the ground element.

An element left out of the GDS's dictionary (`gds: false`) has no way to the ground in flight:
its `wstsControl` commands cannot reach it, since the GDS talks to the ground element only and
nothing in flight carries them on. The ground element is given a component per such element,
`WstsAdapted.<Element>Element` (instance `wsts<Element>`), whose commands are that element's
actions: `MODEL_SET` with the element's models as an enumeration (model_cmd.py), the commands
that name an endpoint with the element's endpoints as enumerations (`FAULT_SET`, `FAULT_CLEAR`,
`FAULT_CLEAR_ALL`, `INJECT_BYTES`, `INJECT_TEXT`, `INJECT_PACKET`, `GPIO_FORCE`, `I2C_REG_SET`,
`REG_SET`, `IRQ_RAISE`, each where the element has an endpoint of its kind: endpoint_cmd.py),
`SIM_PAUSE`, `SIM_RESUME`, `SIM_REBOOT`, `FILE_CORRUPT` and `FILE_TRUNCATE`.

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

from . import endpoint_cmd, model_cmd
from .registers import ADAPTED_MODULE

DIRECTORY = f"{ADAPTED_MODULE}/Elements"
FILE_BASE = "Elements"
#: Offset of the first instance's base ID in wstsControl's block, and the room each has
BASE_OFFSET = 0x100
STRIDE = 0x100
MAX_ELEMENTS = 7

#: Commands every element's component has, besides those that name an endpoint (endpoint_cmd.py,
#: where the element has one) and MODEL_SET (0x00, where it has models): (name, opcode, FPP
#: parameters, description, C++ that builds the action)
COMMANDS = [
    ("SIM_PAUSE", 0x09, "", "Pause the element's simulation", ['action.set("op", "pause");']),
    ("SIM_RESUME", 0x0A, "", "Resume the element's simulation", ['action.set("op", "resume");']),
    ("SIM_REBOOT", 0x0D, "kind: Wsts.SimRebootKind",
     "Reboot the element's computer: it goes down, and boots again after its boot time",
     ['action.set("op", "reboot").set("cause", "ground command");',
      'action.setBool("reset", kind.e == Wsts::SimRebootKind::RESET);']),
    ("FILE_CORRUPT", 0x0F, "path: string size 200, offset: I32, count: U32, mask: U8",
     "Damage a file of the element's flight software: XOR count bytes from offset with mask",
     ['action.set("op", "file_corrupt").set("path", path.toChar());',
      'action.setNum("offset", offset).setNum("count", count).setNum("mask", mask);']),
    ("FILE_TRUNCATE", 0x10, "path: string size 200, $size: U32",
     "Cut a file of the element's flight software off after size bytes",
     ['action.set("op", "file_truncate").set("path", path.toChar()).setNum("size", size);']),
]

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


@dataclass
class Forward:
    """An element the ground element forwards commands to (set by system.py)"""
    element: str
    deployment: str  # its topology's module: names its models' enumeration
    models: List[str] = field(default_factory=list)  # the names its model_set takes
    #: its bus endpoints and their kinds (bytestream, gpio, ...): the commands' enumerations, and
    #: their traffic as telemetry
    endpoints: Dict[str, str] = field(default_factory=dict)
    supplies: List[str] = field(default_factory=list)  # what its POWER_SET names


@dataclass
class Planned:
    forward: Forward
    base_id: int
    models: model_cmd.Plan
    endpoints: endpoint_cmd.Plan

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
        for endpoint in sorted(self.forward.endpoints):
            for suffix, counter, description in TRAFFIC:
                found.append((f"{_identifier(endpoint)}_{suffix}", "U64", f"{description} ({endpoint})",
                              f'static_cast<U64>(traffic.num("bus.{endpoint}.{counter}"))'))
        return found

    def channel_names(self) -> List[str]:
        return ["Reachable"] + [c[0] for c in self.channels()]

    def commands(self) -> List[tuple]:
        """(name, opcode, FPP parameters, description, C++ up to the action) of each command"""
        found = []
        if self.models:
            found.append(("MODEL_SET", 0x00, f"model: {self.models.enum}, key: string size 40, value: string size 120",
                          "Set a parameter of a device model of the element (model_set)",
                          [*endpoint_cmd.lookup("model", self.models.models, "modelName"),
                           "Wsts::JsonObj action;",
                           'action.set("op", "model_set").set("model", modelName).set("key", key.toChar());',
                           'action.set("value", value.toChar());']))
        for name, opcode, role, params, description, cpp in self.endpoints.commands():
            found.append((name, opcode, params, f"{description}, on the element",
                          endpoint_cmd.action_lines(self.endpoints, role, cpp)))
        found += [(name, opcode, params, description, ["Wsts::JsonObj action;", *cpp])
                  for name, opcode, params, description, cpp in COMMANDS]
        return sorted(found, key=lambda c: c[1])

    def enums(self) -> Dict[str, List[str]]:
        """The enumerations its commands take: name, and what its constants name"""
        found = {self.models.enum: self.models.models} if self.models else {}
        found.update(self.endpoints.definitions())
        return found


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
        try:
            endpoints = endpoint_cmd.plan(forward.deployment, forward.endpoints, forward.supplies)
        except ValueError as error:
            raise ValueError(f"element '{forward.element}': {error}") from None
        item = Planned(forward, control_base_id + BASE_OFFSET + index * STRIDE, models, endpoints)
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


def render_fpp(planned: List[Planned], defined_enums: Optional[Dict[str, List[str]]] = None) -> str:
    """The module of every element's component. `defined_enums` are the enumerations the
    deployment defines already (its own, model_cmd.py and endpoint_cmd.py), which are not defined again."""
    lines = [
        "# Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
        "",
        f"module {ADAPTED_MODULE} {{",
        "",
    ]
    written = set(defined_enums or {})
    for item in planned:
        if item.models and item.models.enum not in written:
            written.add(item.models.enum)
            lines += model_cmd.render_enum(item.models) + [""]
        for enum in item.endpoints.enums.values():
            if enum.name not in written:
                written.add(enum.name)
                lines += endpoint_cmd.render_enum(enum, item.forward.deployment) + [""]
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
        for name, opcode, params, description, _ in item.commands():
            lines += endpoint_cmd.render_command(name, opcode, params, description)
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
        *endpoint_cmd.ENUM_ARG_MACRO,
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
    for name, _, params, _, cpp in item.commands():
        lines.append(f"    {endpoint_cmd.handler_signature(name, params)} {{")
        lines += [f"        {line}" for line in cpp]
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
        "# FPP before 3.3 passes the enumerations of a command handler by value",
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
        "if (WSTS_FPP_VERSION AND WSTS_FPP_VERSION VERSION_LESS 3.3.0)",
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
    """Why the enumerations cannot all be defined, or None: one name, two lists"""
    seen = dict(defined_enums)
    for item in planned:
        for name, listed in item.enums().items():
            held = seen.setdefault(name, listed)
            if held != listed:
                what = "models" if item.models and name == item.models.enum else "endpoints"
                return (f"element '{item.forward.element}' has the {what} {', '.join(listed)} and another element "
                        f"of deployment {item.forward.deployment} has {', '.join(held)}: the ground element can "
                        f"have one {name}. Give the elements of one deployment the same {what}")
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
             **({"enum": f"{ADAPTED_MODULE}.{item.models.enum}"} if item.models else {}),
             **({"endpoint_enums": endpoint_cmd.report_enums(item.endpoints)} if item.endpoints else {})}
            for item in planned]
