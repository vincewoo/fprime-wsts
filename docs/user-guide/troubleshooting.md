# Troubleshooting

Fix one problem at a time and rerun from the stage that failed: messages lower in a log
are often consequences of the first one. Most generator errors say what to change, and
many print the YAML to add. Read the whole message first.

Each fix belongs in one of three places:

| Place | Examples |
|---|---|
| The manifest | `substitute`, `keep`, `models`, `cmake.*`, `host.ignore` |
| Your simulation project | `host.cmake` and stand-in headers, a surrogate, a model |
| The flight project | Only when nothing else works: a `#ifndef WSTS_SIM` guard, a missing `#include`. Look for a manifest key first |

## Before generating

| Symptom | Fix |
|---|---|
| `fprime-wsts: command not found`, `cannot import fprime_wsts` | Activate the virtual environment, or [install the toolkit](../getting-started/installation.md) into it |
| `fpp-*` tools complain about the Java version | `unset JAVA_HOME`, so the bundled runtime is used |
| FPP tool version differs from the framework's pin | Install the `requirements.txt` of the F´ checkout your flight project uses |
| `fpp-tools version incompatible` in a build | The element's flight project is on another F´ release than the tools on your path. Build in an environment with its own tools, or, in a system that mixes releases, name it with [`--tools`](systems.md#mixing-f-v43-and-v44) |
| Computers on F´ v4.3 and v4.4 are linked, and nothing crosses the hub | They [serialize sizes differently](systems.md#mixing-f-v43-and-v44) by default |
| Framework or library location missing | The flight project's submodules are not checked out: `git submodule update --init --recursive` in it |
| Your project is on another F´ release | F´ v4.1 to v4.4 are supported ([with the tools the project pins](../getting-started/installation.md#flight-software-on-f-v43)). Older releases may not compile: simulate a tag of the flight project that is on v4.1 or later. F´'s development branch is tested at one commit |
| `the flight project … is not there` | Its submodule is not checked out: `git submodule update --init --recursive` in the simulation project. Or the sandbox moved: `fprime-wsts flight --sandbox DIR` again, or `--pinned` |

## Generate { #generate }

| Message (start) | Cause | Fix |
|---|---|---|
| `deployment X has no main()` | The target OS starts it | Add [`main:`](manifest.md#start-a-deployment-that-has-no-main) |
| `expected exactly one topology in …` | `Top/` defines several | `topology: <Module.Name>` |
| `… has no Top directory, and no single directory …` | `deployment` is not the deployment's directory, or its topology is in a directory the generator cannot pick | Fix `deployment:` (relative to the flight project) and `project:` (relative to the manifest), or name the directory with `topology_dir:` |
| `manifest names instance 'x', which is not in topology` (only with `--strict`; otherwise a warning that leaves the entry out) | Typo, a name from another deployment, or a flight branch without it | Qualified names (`SensorLink.uart`) always work. For a branch without it, generate without `--strict`: [several flight branches](manifest.md#one-manifest-for-several-flight-branches) |
| `manifest requires instance 'x', which is not in topology` | `requires` names an instance this flight branch lacks | This manifest is not for this branch; or take it out of `requires` to leave out what depends on it |
| `devices: D: no surrogate is bound to endpoint 'e'`, `simulators.connections '…': 'x' is neither an instance …`, `link 'l' ends at instance 'x', which is not in topology` (only with `--strict`) | The flight instance behind it is not in this topology | As above: without `--strict` the entry (and what depends on it) is left out |
| `link 'l': 'b[1]' must be <element>.<instance>, with one of the elements …` | A board of a bus names an element the system does not have (often a typo) | Fix the board's end; each board of `kind: bus` is `<element>.<instance>` of an element under `elements` |
| `bus 'l' has two ends in element 'e'` | The master and a board, or two boards, in one element | The master and each board are elements of their own (several boards from one deployment are several elements) |
| `link 'l': 'b' is one end, …; a list of ends is for a link of kind bus` / `'wait' is for a link of kind bus` | A list of ends, or `wait`, on a point-to-point link | Add `kind: bus`, or give one end |
| `instance name 'x' is ambiguous` | Two subtopologies have one | Use the qualified name |
| `instance X (C) cannot build on Linux […] and no surrogate is mapped` | A platform-restricted component outside the catalog | `fprime-wsts scaffold <Component>` in the simulation project [writes a surrogate](surrogates.md#drivers-with-ports-of-their-own), or `substitute` with one the message lists; or, for flight logic that only a test harness kept off the host, `cmake.build_on_host: [<module dir>]` |
| `S cannot replace X (C): connected ports it does not serve` | The surrogate's ports differ | `ports: {flightName: surrogateName}`, an empty value to drop a connection, or a mirror surrogate |
| `Wsts.SimRegister cannot stand in for X: …` | A command or other port on the register interface | `ports: {<port>: }` to drop it, or a mirror surrogate |
| `surrogate component … was not found` | A project surrogate the analysis cannot see | Is it in the simulation project, named in `catalogs:` or `substitute`, and added by `library.cmake`? FPP names are `Module.Component` |
| `endpoint 'e' is used by both A and B` | Two instances share a base name | `endpoint:` on one |
| `model 'm' attaches to endpoint 'e', which no surrogate is bound to` | `endpoint: none` on the instance's `substitute` entry; or (only with `--strict`) a wrong endpoint name or a flight branch without the instance | The message lists the endpoints |
| `… registers CONFIGURATION_OVERRIDES directly` | The override call is in `library.cmake` | Move it to `config/CMakeLists.txt` and `add_fprime_subdirectory()` it |
| `uses FPP files from the simulation project … but it has no library.cmake` | Simulation modules with no build | Add a `library.cmake` |
| `simulator instances outside the 'ids' window …` | A simulator's base ID is above the share of IDs that flight software routes to this deployment | Give the simulator a base ID inside the window, above the flight instances' highest ID (the message gives it), or widen `ids` if flight really routes more here |
| `base ID … for instance …` from FPP | A simulator instance's IDs collide | Move the simulator's base ID; flight IDs never move |
| `…yaml:<line>:<column>: not valid YAML` | A syntax error in a manifest or catalog | Fix it at the place named: an unclosed `[` or `{`, a tab, a missing space after `:` |
| A Python traceback instead of `fprime-wsts: error:` | A toolkit bug | Report it with the traceback and the manifest |

## Host check

| Missing | Fix |
|---|---|
| A header of a common package (`libusb-1.0`, `gpiod`, `openssl`) | Install the development package the check hints at |
| A board or SDK header (`sam.h` and its like are [provided](../samd.md#a-project-with-its-own-drivers)) | A stand-in under `host/include/`, added by `cmake.include_early: [host.cmake]` |
| A library (`-lfoo`) | Install it, add a host build under `host/lib` (`link_directories` in `host.cmake`), or stand in for the module |
| A `REQUIRED` package | Install it, or `cmake.cache: {<Pkg>_DIR: …}` |
| `32-bit build` (`-m32`), with `cmake.bits: 32` | Install the compiler's 32-bit runtime (`gcc-multilib`, `g++-multilib` on Debian/Ubuntu), or drop `cmake.bits` |
| A false positive | `host.ignore: [<name>]` |

## Configure (`fprime-wsts build`, or `fprime-util generate`)

| Symptom | Fix |
|---|---|
| `build directory … already exists` | Use `fprime-wsts build`, which configures only when it has to. By hand: run only `fprime-util build`, or `fprime-util generate -f` |
| `Cannot find source file` on an SDK path | The SDK warning from `generate`: `cmake.stub_variants`, or one of its other options |
| A library's `library.cmake` stops: a variable is not set | `cmake.cache: {VAR: value}`; if it needs a function first, `cmake.include_early` |
| A target defined twice | `cmake.exclude_subdirectories` on the duplicate |
| A changed `cmake.cache` value has no effect | The build directory cached the old one. `fprime-wsts build` configures again by itself; for a directory made by hand, `fprime-wsts build --fresh` or `fprime-util generate -f` |
| `restrict_platforms` stops configuration | A platform library's module is added on the host: `cmake.exclude_subdirectories` |

## Compile and link

| Symptom | Fix |
|---|---|
| `'memcpy'` (or `strlen`, `std::…`) `was not declared` in flight or library code | The flight compiler's headers included it indirectly: `cmake.cxx_flags: {<module>: ["-include cstring"]}` |
| `vxWorks.h`, `taskLib.h`, `semLib.h`: `No such file` from a project component | Code that calls the VxWorks kernel: add `shims: [vxworks]` to the manifest ([VxWorks API shim](../vxworks-shim.md)) and regenerate |
| `zephyr/kernel.h`: `No such file` from project code | Add `shims: [zephyr]` to the manifest ([Zephyr deployments](../zephyr.md)) and regenerate |
| `no such instruction` from the assembler, for `wfi`, `cpsid` or `dsb` | Add `shims: [cortex-m]` to the manifest ([The main loop](../samd.md#the-main-loop)) and regenerate |
| A board header, or a VxWorks call the shim does not have: `No such file` or an undeclared name | The component is OS- or board-specific: substitute its instances, stand in for the header, or guard the code with `#ifndef WSTS_SIM` |
| Errors in topology code naming a driver type or enumerator | A catalog or manifest entry's `compat:` can declare it (see the SPI entry of `catalog/wsts-catalog.yaml`) |
| `undefined reference` into a module built from its stub variant | The stub is not enough (the report says what it lacks): a stand-in module, or substitute the instance |
| `undefined reference` to a plain C++ library of the project | `cmake.extra_subdirectories: [<dir>]`, and `cmake.depends` if the topology needs it |
| Sanitizer symbols (`__asan_…`) undefined | `BUILD_TESTING` or `ENABLE_SANITIZER_*` is set for the build: remove it |
| `-Werror` on warnings the flight compiler does not give | `cmake.cxx_flags: {<module>: ["-Wno-error=<warning>"]}` |

## Run

| Symptom | Fix |
|---|---|
| `assert: {file, line, instances}` with a `kept: true` instance | A kept component reached hardware. Substitute it: standard error prints the entry to add |
| An assert in a flight device manager | It checks something the model does not provide (an ID register, a reply): add it to the model |
| An assert in `Os/MutexInterface.hpp` under `BufferManager` or `GenericHub` | A deployment behind a hub, run alone with its hub driver kept as a real socket: the link is down and buffers run out. Substitute the hub driver or simulate the system. Flight software would do the same with the other computer off |
| The machine stays busy after a run (`fprime_gds…comm` at 100 %) | A GDS child left by a run of an earlier version of the toolkit, which ended only the GDS itself: `pkill -f fprime_gds.executables`. `fprime-wsts run` now ends the GDS's whole process group |
| `Address already in use` before the bridge opens | Another run holds the port: stop it, change `bridge:`, or run with `--auto-ports` |
| The GDS is connected but shows no events or telemetry | The ground link is not framed as the GDS expects by default: give the framing under `run.gds_args` (for example `[--framing-selection, fprime]`) in the manifest of the deployment, or of the ground element of a system |
| `tick` stays at 0 | The tick source is not simulated (`generate` warned), or the run is paused |
| `errors` > 0 in the final status | An endpoint without a model, or a model that rejects what flight sends. `--record run.jsonl` shows each transaction |
| Links down in a system | One element did not start or did not open its link driver: check its `sim.log` |
| A bus never comes up | `wait: all` waits for every board: a board that did not start keeps the run waiting. Check that board's `sim.log`, or use `wait: any` to start with boards missing |
| `the elements were built from different states of the checkout` (from `run --gds`, or as a warning of `build`) | One element was built before a commit or a local change and another after, so their dictionaries carry different versions and the GDS cannot merge them: `fprime-wsts build <system> --fresh` |
| Injected telemetry values are overwritten | A free-running model sends again before the once-a-second downlink: silence it first |
| Events arrive late, even after `clear_histories()` | Expected for elements behind a hub |

## Getting more detail

- **Logs:** `<dir>/wsts-logs/sim.log`, `gds.log` and `build.log` (per element for a system).
- **The report:** `wsts-report.md` says what was replaced and what was kept.
- **A recording:** `--record run.jsonl` logs every bus transaction with its status.
- **A backtrace:** run the binary under `gdb` from the generated directory, with
  `WSTS_BRIDGE` set to the manifest's bridge address:

    ```bash
    gdb -q --batch -ex run -ex bt --args build-artifacts/Linux/MyDeployment/bin/MyDeployment -a 127.0.0.1 -p 50000
    ```

Still stuck? [Open an issue](https://github.com/vincewoo/fprime-wsts/issues) with the
manifest, the error and the report.
