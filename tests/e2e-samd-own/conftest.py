"""End-to-end tests of a microcontroller project whose drivers are its own, with ports of their own, and of
surrogates exactly as `fprime-wsts scaffold` writes them (docs/samd.md).

The project is the one of tests/e2e-samd with tests/release/samd-own-drivers.patch on top, which puts a
timer, a UART, an I2C and an SPI driver of a made-up project in place of the library's:

    tests/release/samd-own-drivers.sh ../samd-reference ../samd-own-sim
    D=../samd-own-sim/wsts/CuriosityReference
    pytest tests/e2e-samd-own -p fprime_wsts.pytest_plugin --wsts-deployment "$D" --wsts-gds \\
        --dictionary "$D/build-artifacts/Linux/CuriosityReference/dict/TopTopologyDictionary.json"
"""
import pytest


@pytest.fixture
def gds(wsts_simulation, wsts, fprime_test_api):
    """GDS test API, with the deployment guaranteed to be up first"""
    fprime_test_api.clear_histories()
    return fprime_test_api
