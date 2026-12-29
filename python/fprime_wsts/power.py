"""Switched power (docs/user-guide/power.md): what a manifest's `power` section says, for a deployment.

A supply gives power to devices on the bus, and is switched by a GPIO pin flight software drives.
`plan_supplies` finds where each named device is (an endpoint, and an address on it) and which
models are that device; the generated set-up tells `Wsts::Power` (Wsts/Core/Power.hpp), which does
the switching. The supply of another computer of the system has no devices here: whoever runs the
system reads its state (`power.<supply>` in the bridge's status) and starts or stops that computer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from .fpp import MissingFlightName, WstsError
from .manifest import I2C_ANY_ADDRESS, Manifest, SupplySpec
from .simulators import SimulatorPlan, parse_address

#: What `devices` may name, for messages
DEVICE_KINDS = "a model (models), a bus device (devices) or an endpoint"


@dataclass
class PoweredDevice:
    """One entry of a supply's `devices`: where it is on the bus, and what stands for it"""
    name: str
    kind: str  # of its endpoint; none for a model without one
    endpoint: Optional[str] = None
    address: Optional[int] = None  # None: everything on the endpoint
    models: List[str] = field(default_factory=list)
    components: List[str] = field(default_factory=list)  # simulator instances behind a bus device


@dataclass
class PlannedSupply:
    spec: SupplySpec
    devices: List[PoweredDevice] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def jams(self) -> List[str]:
        """The I2C buses that hang while it is off"""
        if self.spec.unpowered != "jams_bus":
            return []
        return sorted({device.endpoint for device in self.devices})


def _on_endpoint(manifest: Manifest, sim: SimulatorPlan, endpoint: str, kinds: Dict[str, str]) -> PoweredDevice:
    """Everything on an endpoint: its models, its simulators, the end of a link"""
    found = PoweredDevice(endpoint, kinds[endpoint], endpoint)
    found.models = [m.name for m in manifest.models if m.endpoint == endpoint and m.kind != "none"]
    for device in sim.devices:
        if device.endpoint == endpoint:
            found.components += _behind(sim, device.instance)
    return found


def _behind(sim: SimulatorPlan, adapter: str) -> List[str]:
    """A bus device adapter, and the simulator components connected to it: they are the device"""
    added = {item.name for item in sim.added}
    found = [adapter]
    for connection in sim.connections:
        for one, other in ((connection.from_instance, connection.to_instance),
                           (connection.to_instance, connection.from_instance)):
            if one == adapter and other in added and other not in found:
                found.append(other)
    return found


def plan_supplies(manifest: Manifest, sim: SimulatorPlan, kinds: Dict[str, str]) -> List[PlannedSupply]:
    """Where the devices of each supply are. `kinds`: endpoint -> what it carries"""
    from .generate import resolve_instance

    planned: List[PlannedSupply] = []
    powered: Dict[Tuple[str, Optional[int]], str] = {}  # (endpoint, address or None) -> supply
    models = {model.name: model for model in manifest.models}
    for spec in manifest.power:
        where = f"power: {spec.name}"
        if spec.switch is not None:
            kind = kinds.get(spec.switch)
            if kind is None:
                pins = sorted(name for name, k in kinds.items() if k == "gpio")
                raise MissingFlightName(
                    f"power '{spec.name}': there is no pin '{spec.switch}' to switch it. GPIO endpoints: "
                    f"{', '.join(pins) or 'none'}", "power", spec, spec.name, spec.switch)
            if kind != "gpio":
                raise WstsError(f"{where}: switch '{spec.switch}' is a {kind} endpoint. A supply is switched by a GPIO pin "
                                "that flight software drives")
        supply = PlannedSupply(spec)
        for name in spec.devices:
            model = models.get(name)
            if model is not None:
                device = PoweredDevice(name, model.kind, models=[name])
                if model.kind != "none":
                    device.endpoint = model.endpoint
                    device.address = model.address if model.kind in ("i2c", "packet") else None
            else:
                adapter = resolve_instance(name, [d.instance for d in sim.devices])
                if adapter is not None:
                    served = next(d for d in sim.devices if d.instance == adapter)
                    device = PoweredDevice(name, served.kind, served.endpoint,
                                           parse_address(served.spec.options) if served.kind == "i2c" else None,
                                           components=_behind(sim, adapter))
                elif name in kinds:
                    device = _on_endpoint(manifest, sim, name, kinds)
                else:
                    known = sorted({*models, *(d.instance for d in sim.devices), *kinds})
                    raise MissingFlightName(
                        f"power '{spec.name}': there is no device '{name}': it names {DEVICE_KINDS}. There are: "
                        f"{', '.join(known) or 'none'}", "power", spec, spec.name, name)
            if device.endpoint is not None:
                if device.endpoint == spec.switch:
                    raise WstsError(f"{where}: '{name}' is on {spec.switch}, the pin that switches the supply")
                for (endpoint, address), other in powered.items():
                    if endpoint == device.endpoint and (address == device.address or None in (address, device.address)):
                        raise WstsError(
                            f"{where}: '{name}' has its power from supply '{other}' already. A device has one supply"
                            if other != spec.name else f"{where}: '{name}' is named twice (by its endpoint {endpoint})")
                powered[(device.endpoint, device.address)] = spec.name
            elif any(name in other.models for s in planned for other in s.devices):
                raise WstsError(f"{where}: '{name}' has its power from another supply already. A device has one supply")
            if spec.unpowered == "jams_bus" and device.kind != "i2c":
                raise WstsError(f"{where}: 'unpowered: jams_bus' is for I2C devices, and '{name}' is "
                                f"{'without an endpoint' if device.endpoint is None else f'on a {device.kind} endpoint'}")
            supply.devices.append(device)
        planned.append(supply)
    return planned


def _address(device: PoweredDevice) -> str:
    if device.address is None:
        return ""
    if device.address == I2C_ANY_ADDRESS:
        return ", Wsts::PACKET_ANY_ADDRESS" if device.kind == "packet" else ", Wsts::I2C_ANY_ADDRESS"
    return f", {device.address:#x}"


def setup_lines(supplies: List[PlannedSupply], text: Callable[[str], str], instance: Callable[[str], str]) -> List[str]:
    """C++ of the generated set-up. `text` writes a string literal, `instance` an F Prime instance"""
    if not supplies:
        return []
    lines = ["", "    // Switched power (docs/user-guide/power.md)", "    {", "        Wsts::Power& power = Wsts::Power::get();"]
    for supply in supplies:
        name, spec = text(supply.name), supply.spec
        lines.append(f"        power.addSupply({name}, {text(spec.switch or '')}, {str(spec.on_when == 'high').lower()}, "
                     f"{spec.settle_ms});")
        for device in supply.devices:
            if device.endpoint is not None:
                lines.append(f"        power.addDevice({name}, {text(device.endpoint)}{_address(device)});")
            lines += [f"        power.addModel({name}, {text(model)});" for model in device.models]
            lines += [f"        Wsts::powerComponent({name}, &{instance(component)});" for component in device.components]
        lines += [f"        power.addJam({name}, {text(endpoint)});" for endpoint in supply.jams]
    return lines + ["    }"]


def report(supplies: List[PlannedSupply]) -> List[dict]:
    """The report's `power` section"""
    found = []
    for supply in supplies:
        spec = supply.spec
        found.append({
            "name": spec.name, "switch": spec.switch, "on_when": spec.on_when, "settle_ms": spec.settle_ms,
            **({"element": spec.element} if spec.element else {
                "unpowered": spec.unpowered,
                "devices": [{"name": d.name, "kind": d.kind, "endpoint": d.endpoint,
                             **({"address": "any" if d.address == I2C_ANY_ADDRESS else d.address}
                                if d.address is not None else {}),
                             **({"models": d.models} if d.models and d.models != [d.name] else {}),
                             **({"components": d.components} if d.components else {})}
                            for d in supply.devices]})})
    return found


def describe(supply: dict) -> str:
    """What switches a supply of a report, for a person"""
    if not supply["switch"]:
        return "always on (`power_set` or a plant switches it)"
    return f"on while `{supply['switch']}` is {supply['on_when']}"


def render_report(supplies: List[dict]) -> List[str]:
    """The Power section of the report in Markdown"""
    if not supplies:
        return []
    lines = ["", "## Power", "",
             "Supplies that are switched during a run. A device without power does not answer, and loses what flight "
             "software wrote to it (docs/user-guide/power.md).", "",
             "| Supply | Switched | Settles | Powers |", "|---|---|---|---|"]
    for supply in supplies:
        if supply.get("element"):
            powers = f"the computer of element {supply['element']}"
        else:
            powers = ", ".join(
                f"{d['name']}" + (f" (`{d['endpoint']}`" + (f" at {d['address']:#x}" if isinstance(d.get("address"), int) else "")
                                  + ")" if d["endpoint"] and d["endpoint"] != d["name"] else "")
                for d in supply["devices"])
            if supply["unpowered"] == "jams_bus":
                powers += "; without power the bus hangs"
        settles = f"{supply['settle_ms']} ms" if supply["settle_ms"] else "at once"
        lines.append(f"| {supply['name']} | {describe(supply)} | {settles} | {powers} |")
    return lines


def keeps_state(cls: str, header: Optional[Path]) -> bool:
    """Whether a model of class `cls` cannot lose what it holds with its power, as its header reads: it neither
    saves its state (what it held at set-up is then put back) nor is told of its power"""
    from . import boots

    if boots.saves(cls, header) is not False:
        return False
    return "onPower" not in header.read_text(errors="replace")


def notes(supplies: List[PlannedSupply], keeping: List[str]) -> List[str]:
    """Fidelity notes. `keeping`: models that keep what they hold when their power goes"""
    found = []
    if any(supply.devices for supply in supplies):
        found.append(
            "Switched power: a device has its power or has not. Inrush, brownout voltages, the load on a supply and "
            "current through the data lines of a device that is off are not simulated.")
    lost = {name for supply in supplies for device in supply.devices for name in device.models}
    for name in keeping:
        if name in lost:
            found.append(
                f"model '{name}' does not answer without power, and keeps what flight software wrote to it: give it "
                "save() and restore(), or onPower() (docs/device-models.md).")
    return found
