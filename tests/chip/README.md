# A program built for the chip

`CuriosityReference.elf.xz` is the flight project of `tests/release/samd.sh` (the reference project of
`fprime-samd`, with `samd-probe.patch`) as its own toolchain builds it for a SAMD21G17D, without debug information.
The tests of `memory` in a manifest read it (`docs/user-guide/memory.md`): `python/tests/test_memory.py`, and
`tests/e2e-samd/test_memory.py` with a simulation of the same sources.

`depths.json` says how deep its stack gets, in bytes: at start-up, in its ticks, and with each command. `emulate.py`
measured that by running the program in an emulator of the processor. `cycles.json` says how many cycles of the processor
the main loop takes in each tick, idle and after each command (`cycles.py`), for `tests/e2e-samd/test_processor.py`.

All of it belongs to the commits that `tests/release/samd.sh` names. When those move on, make them again:

1. Fetch the project, and build it as its README says, with GCC for ARM and Microchip's headers, for size:

    ```bash
    tests/release/samd.sh ../samd-reference
    ```

    ```bash
    cd ../samd-reference && fprime-util generate samd21g17 -DCMAKE_BUILD_TYPE=MinSizeRel && fprime-util build samd21g17
    ```

2. Run it in the emulator:

    ```bash
    pip install unicorn capstone
    ```

    ```bash
    python tests/chip/emulate.py CuriosityReference.elf TopTopologyDictionary.json > tests/chip/depths.json
    ```

    ```bash
    python tests/chip/cycles.py CuriosityReference.elf TopTopologyDictionary.json > tests/chip/cycles.json
    ```

    The median of `idle`, divided by 48, is the `cpu.tick_us` that CI and `tests/e2e-samd/conftest.py` give.

3. Keep the program without its debug information:

    ```bash
    arm-none-eabi-objcopy --strip-debug CuriosityReference.elf && xz CuriosityReference.elf
    ```

The program holds code of F´, `fprime-samd` and its reference project (Apache 2.0) and of newlib, the C library of the
toolchain (BSD licenses).
