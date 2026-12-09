"""MODEL_SET with the deployment's models as an enumeration (model_cmd.py): the names of the
constants, the generated component, and what generating a deployment adds for it."""

import pytest

from fprime_wsts import model_cmd
from fprime_wsts.fpp import WstsError
from fprime_wsts.generate import generate

from mission import MISSION, element_data, element_manifest, needs_fpp


def test_constants_are_the_model_names_where_they_can_be():
    found = model_cmd.plan("Payload", ["imu", "state", "temp-sensor", "2nd", "default"])
    assert found.enum == "PayloadModels"
    assert found.constants == ["imu", "state", "temp_sensor", "m_2nd", "default_"]
    assert found.models == ["imu", "state", "temp-sensor", "2nd", "default"]
    # FPP keywords are escaped where FPP names them; C++ keywords are given a _ for both
    fpp = model_cmd.render_fpp(found)
    assert "    imu = 0 @< Model imu" in fpp
    assert "    $state = 1 @< Model state" in fpp
    assert "    default_ = 4 @< Model default" in fpp
    assert "      model: PayloadModels @< The model" in fpp
    # The handler gives the action each model's own name
    header = model_cmd.render_header(found)
    assert 'static const char* const NAMES[] = {"imu", "state", "temp-sensor", "2nd", "default"};' in header
    assert '"model_set"' in header


def test_two_models_with_one_constant_are_an_error():
    with pytest.raises(ValueError, match="'a.b' and 'a_b' would both be a_b in DModels"):
        model_cmd.plan("D", ["a.b", "a_b"])


def test_the_enumeration_is_named_after_the_deployment():
    # Each element of a system has its own: one type name with two definitions conflicts in the merged dictionary
    assert model_cmd.enum_name("Cdh") == "CdhModels"
    assert model_cmd.enum_name("Ref.Top") == "Ref_TopModels"
    assert not model_cmd.Plan("XModels")


@needs_fpp
def test_generated_deployment_has_model_set_by_enumeration(tmp_path):
    result = generate(MISSION, element_manifest("payload"), tmp_path / "out")
    out = tmp_path / "out"
    top = out / "Payload" / "Top"
    assert f"instance {model_cmd.INSTANCE}: WstsAdapted.ModelControl base id" in (top / "wsts_instances.fpp").read_text()
    assert f"instance {model_cmd.INSTANCE}\n" in (top / "topology.fpp").read_text()
    assert 'add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/WstsAdapted/ModelControl")' in (
        out / "CMakeLists.txt").read_text()
    fpp = (out / "WstsAdapted" / "ModelControl" / "ModelControl.fpp").read_text()
    names = [m["name"] for m in element_data("payload")["models"]]
    for index, name in enumerate(names):
        assert f"    {name} = {index} @< Model {name}" in fpp

    commands = result.report["control"]["model_commands"]
    assert commands["instance"] == model_cmd.INSTANCE and commands["enum"] == "WstsAdapted.PayloadModels"
    assert [m["model"] for m in commands["models"]] == names
    # In the anchor's block, which has no IDs of its own
    assert commands["base_id"] == result.report["control"]["setup_base_id"] + model_cmd.BASE_OFFSET
    assert "Payload.wstsModels.MODEL_SET" in result.report["dictionary"]["added"]["commands"]
    assert "`wstsModels.MODEL_SET` names the model by `WstsAdapted.PayloadModels`" in (out / "wsts-report.md").read_text()


@needs_fpp
def test_no_models_or_no_control_no_component(tmp_path):
    result = generate(MISSION, element_manifest("payload", models=None), tmp_path / "none")
    assert "model_commands" not in result.report["control"]
    assert not (tmp_path / "none" / "WstsAdapted" / "ModelControl").exists()
    result = generate(MISSION, element_manifest("payload", control=False), tmp_path / "bare")
    assert "model_commands" not in result.report["control"]
    assert not (tmp_path / "bare" / "WstsAdapted" / "ModelControl").exists()


@needs_fpp
def test_two_models_with_one_constant_stop_generate(tmp_path):
    models = element_data("payload")["models"]
    twin = dict(next(m for m in models if m["name"] == "imu"), name="i.mu")
    clash = dict(twin, name="i_mu")
    with pytest.raises(WstsError, match="would both be i_mu in PayloadModels"):
        generate(MISSION, element_manifest("payload", models=models + [twin, clash]), tmp_path / "out")
