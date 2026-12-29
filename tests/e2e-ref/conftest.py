"""End-to-end tests of F Prime's own Ref deployment, as the older releases have it (v4.1, v4.2), and a
headless GDS. The examples are written in FPP that those releases do not have.

In a copy that `tests/release/prepare.sh v4.2.0 <copy>` made, with that release's tools:

    fprime-wsts init examples/ref --output examples/ref-sim --no-submodule
    fprime-wsts build examples/ref-sim/wsts.yaml
    D=examples/ref-sim/wsts/Ref
    pytest tests/e2e-ref -p fprime_wsts.pytest_plugin --wsts-deployment "$D" --wsts-gds \
        --dictionary "$D/build-artifacts/Linux/Ref/dict/RefTopologyDictionary.json"
"""
import pytest


@pytest.fixture
def gds(wsts_simulation, wsts, fprime_test_api):
    """GDS test API, with the deployment guaranteed to be up first"""
    fprime_test_api.clear_histories()
    return fprime_test_api
