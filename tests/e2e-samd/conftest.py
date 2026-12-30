"""End-to-end tests of fprime-samd's reference deployment, flight code for a SAMD21 without an
operating system, and a headless GDS (docs/samd.md).

With the project that `tests/release/samd.sh ../samd-reference` fetched, and its tools:

    fprime-wsts init ../samd-reference --deployment CuriosityReference --output ../samd-sim --no-submodule
    xz -dc tests/chip/CuriosityReference.elf.xz > ../samd-sim/CuriosityReference.elf
    printf '\\nmemory:\\n  elf: CuriosityReference.elf\\ncpu:\\n  tick_us: 496\\n' >> ../samd-sim/wsts.yaml
    fprime-wsts build ../samd-sim/wsts.yaml
    D=../samd-sim/wsts/CuriosityReference
    pytest tests/e2e-samd -p fprime_wsts.pytest_plugin --wsts-deployment "$D" --wsts-gds \
        --dictionary "$D/build-artifacts/Linux/CuriosityReference/dict/TopTopologyDictionary.json"
"""
import pytest


@pytest.fixture
def gds(wsts_simulation, wsts, fprime_test_api):
    """GDS test API, with the deployment guaranteed to be up first"""
    fprime_test_api.clear_histories()
    return fprime_test_api
