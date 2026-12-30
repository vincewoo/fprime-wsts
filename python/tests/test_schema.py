"""The JSON Schemas of the manifests (schemas/): what editors complete and check against.
They are written by hand, so they are held to the keys the parser accepts."""

import json

import pytest
import yaml

from fprime_wsts import boots, manifest, system
from fprime_wsts.manifest import TOOLKIT_ROOT

SCHEMAS = TOOLKIT_ROOT / "schemas"
SIM = TOOLKIT_ROOT / "examples" / "mission-sim"


def schema(name):
    return json.loads((SCHEMAS / f"{name}.schema.json").read_text())


def keys(node):
    return set(node["properties"])


def test_the_deployment_schema_has_the_keys_the_parser_accepts():
    top = schema("wsts")
    properties = top["properties"]
    assert keys(top) == manifest.KNOWN_KEYS and top["required"] == ["deployment"]
    assert not top["additionalProperties"], "a misspelt key is flagged while typing"
    assert keys(properties["substitute"]["items"]) == manifest.SUBSTITUTE_KEYS
    assert keys(properties["simulators"]) == manifest.SIMULATOR_KEYS
    assert keys(properties["devices"]["items"]) == manifest.DEVICE_KEYS
    assert keys(properties["models"]["items"]) == manifest.MODEL_KEYS
    assert keys(properties["telemetry"]["oneOf"][1]) == manifest.TELEMETRY_KEYS
    assert keys(properties["clocks"]["items"]) == manifest.CLOCK_KEYS
    assert keys(properties["cmake"]) == manifest.CMAKE_KEYS
    assert keys(properties["libraries"]) == manifest.LIBRARY_KEYS
    assert keys(properties["run"]) == manifest.RUN_KEYS
    assert keys(properties["files"]) == manifest.FILES_KEYS
    assert keys(properties["host"]) == manifest.HOST_KEYS
    assert keys(properties["time"]) == manifest.TIME_KEYS
    assert keys(properties["reboot"]) == manifest.REBOOT_KEYS == set(boots.DEFAULTS)
    assert keys(properties["memory"]) == manifest.MEMORY_KEYS
    assert keys(properties["cpu"]) == manifest.CPU_KEYS
    assert keys(properties["ground_relay"]) == manifest.GROUND_RELAY_KEYS
    assert keys(properties["ground_relay"]["properties"]["passes"]["oneOf"][1]) == manifest.GROUND_PASS_KEYS
    assert set(properties["time"]["properties"]["mode"]["enum"]) <= set(manifest.TIME_MODES)
    assert set(properties["shims"]["items"]["enum"]) == set(manifest.SHIMS)
    assert keys(properties["setup"]["oneOf"][1]) == manifest.SETUP_KEYS
    snippet = properties["setup"]["oneOf"][1]["properties"]["code"]["oneOf"][1]["items"]["oneOf"][1]
    assert keys(snippet) == manifest.SNIPPET_KEYS
    assert set(properties["models"]["items"]["properties"]["kind"]["enum"]) == set(manifest.MODEL_KINDS)
    check_dynamics(properties["dynamics"], system=False)


def check_dynamics(node, system):
    """The plants of `dynamics` (docs/dynamics.md), with what each mapping may hold"""
    from fprime_wsts import dynamics

    item = node["items"]
    assert keys(item) == dynamics.SPEC_KEYS
    element = {"element"} if system else set()
    target_keys = lambda targets: set(targets) | {key for extra in targets.values() for key in extra}
    inputs = item["properties"]["inputs"]["additionalProperties"]
    assert keys(inputs) == element | target_keys(dynamics.INPUT_TARGETS) | dynamics.INPUT_TRANSFORMS
    outputs = item["properties"]["outputs"]["additionalProperties"]["oneOf"]
    assert keys(outputs[0]) == element | target_keys(dynamics.OUTPUT_TARGETS) | dynamics.OUTPUT_TRANSFORMS
    assert outputs[1]["items"] == outputs[0]
    assert keys(item["properties"]["socket"]["oneOf"][1]) == dynamics.SOCKET_KEYS
    assert keys(item["properties"]["fortytwo"]["oneOf"][1]) == dynamics.FORTYTWO_KEYS
    assert [branch["required"] for branch in item["oneOf"]] == [[kind] for kind in dynamics.KINDS]


def test_the_ids_window_is_a_pair_in_a_deployment_and_a_system():
    from fprime_wsts.fpp import WstsError
    from fprime_wsts.manifest import parse_manifest

    assert parse_manifest({"deployment": "D", "ids": [0, "0x0FFFFFFF"]}).id_window == (0, 0x0FFFFFFF)
    for bad in ([5], [10, 5], "0x10"):
        with pytest.raises(WstsError, match=r"'ids' must be \[first, last\]"):
            parse_manifest({"deployment": "D", "ids": bad})
    assert keys(schema("wsts"))  >= {"ids"}
    assert schema("wsts")["properties"]["ids"]["maxItems"] == 2


def test_the_system_schema_has_the_keys_the_parser_accepts():
    top = schema("wsts-system")
    assert keys(top) == system.SYSTEM_KEYS
    assert keys(top["properties"]["elements"]["additionalProperties"]["oneOf"][1]) == system.ELEMENT_KEYS
    assert keys(top["properties"]["links"]["items"]) == system.LINK_KEYS
    assert set(top["properties"]["links"]["items"]["properties"]["kind"]["enum"]) == system.LINK_KINDS
    check_dynamics(top["properties"]["dynamics"], system=True)


@pytest.mark.parametrize("file, name", [("cdh.yaml", "wsts"), ("payload.yaml", "wsts"), ("wsts-system.yaml", "wsts-system")])
def test_the_example_manifests_fit_the_schemas(file, name):
    jsonschema = pytest.importorskip("jsonschema")
    text = (SIM / file).read_text()
    assert text.startswith(f"# yaml-language-server: $schema=../../schemas/{name}.schema.json")
    jsonschema.validate(yaml.safe_load(text), schema(name))


def test_the_cmake_bits_property_is_32_or_64():
    cmake = schema("wsts")["properties"]["cmake"]["properties"]
    assert [branch["enum"] for branch in cmake["bits"]["oneOf"]] == [[32, 64], ["32", "64"]]
    jsonschema = pytest.importorskip("jsonschema")
    for value in (32, 64, "32", "64"):
        jsonschema.validate({"deployment": "D", "cmake": {"bits": value}}, schema("wsts"))
    for value in (16, 8, "wide"):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate({"deployment": "D", "cmake": {"bits": value}}, schema("wsts"))


def test_the_schema_flags_what_the_parser_refuses():
    jsonschema = pytest.importorskip("jsonschema")
    for data in ({"deployment": "D", "substitutes": []}, {"keep": []}, {"deployment": "D", "bridge": "udp:1"},
                 {"deployment": "D", "models": [{"name": "m", "class": "C", "endpoint": "e", "kind": "can"}]}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(data, schema("wsts"))
