"""End-to-end tests of a ground relay, against Cdh with a radio-like ground link
(examples/mission-sim/cdh-radio.yaml) and a headless GDS.

Run from the repository root, after `fprime-wsts build examples/mission-sim/wsts/CdhRadio`:

    D=examples/mission-sim/wsts/CdhRadio
    pytest tests/e2e-radio -p fprime_wsts.pytest_plugin --wsts-deployment "$D" --wsts-gds \
        --dictionary "$D/build-artifacts/Linux/Cdh/dict/CdhTopologyDictionary.json"

The flight com stack's driver is replaced by a byte stream surrogate; the transceiver model
on its endpoint passes the bytes to a ground relay, which connects to the GDS. Commands and
telemetry cross all of it.
"""
from pathlib import Path

import pytest


@pytest.fixture
def gds(wsts_simulation, wsts, fprime_test_api):
    """GDS test API, with the deployment guaranteed to be up first. Simulated time is held to
    real time: in stepped time (`--wsts-stepped`) the deployment otherwise runs as fast as the host
    computes, faster than the GDS decodes its downlink, and events arrive later and later."""
    wsts.set_rate(1)
    fprime_test_api.clear_histories()
    return fprime_test_api


@pytest.fixture(scope="session")
def deployment_dir(request):
    return Path(request.config.getoption("--wsts-deployment"))
