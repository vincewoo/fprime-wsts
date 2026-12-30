"""End-to-end tests of F Prime's Zephyr reference deployment, its flight code unchanged, and a
headless GDS (docs/zephyr.md).

With the project that `tests/release/zephyr.sh ../zephyr-reference` fetched, and its tools:

    fprime-wsts init ../zephyr-reference --output ../zephyr-sim --no-submodule
    fprime-wsts build ../zephyr-sim/wsts.yaml
    D=../zephyr-sim/wsts/ReferenceDeployment
    pytest tests/e2e-zephyr -p fprime_wsts.pytest_plugin --wsts-deployment "$D" --wsts-gds \
        --dictionary "$(ls "$D"/build-artifacts/Linux/*/dict/ReferenceDeploymentTopologyDictionary.json)"
"""
import pytest


@pytest.fixture
def gds(wsts_simulation, wsts, fprime_test_api):
    """GDS test API, with the deployment guaranteed to be up first"""
    fprime_test_api.clear_histories()
    return fprime_test_api
