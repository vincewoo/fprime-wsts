# Installation

## Requirements

| | |
|---|---|
| Operating system | Linux (the simulated deployment uses the F´ Linux/POSIX OS layer) |
| Build tools | git and a C++ compiler (GCC or Clang); CMake and Ninja are installed with the F´ tools below |
| Python | 3.10 or later, with `venv` and the development headers |
| F´ | v4.4.2, pinned as a submodule of this repository; nothing to install separately. Flight projects may be on v4.4 or v4.3 |

On Ubuntu or Debian:

```bash
sudo apt install build-essential git python3-dev python3-venv
```

No target toolchain is needed: not for a Linux flight deployment, and not for a VxWorks one.

## Get the toolkit

Clone the repository with its submodules (`lib/fprime` and `lib/fprime-vxworks`):

```bash
git clone --recurse-submodules https://github.com/vincewoo/fprime-wsts.git
```

```bash
cd fprime-wsts
```

If you cloned without `--recurse-submodules`, fetch them now:

```bash
git submodule update --init
```

## Install into a virtual environment

```bash
python3 -m venv venv && . venv/bin/activate
```

```bash
pip install -r lib/fprime/requirements.txt -e ./python
```

This installs the F´ tools (`fprime-util`, `fprime-gds`, the FPP tools) at the versions the
framework pins, and `fprime-wsts` itself, in editable mode.

Check that it worked:

```bash
fprime-wsts --help
```

!!! warning "FPP tools and Java"

    The FPP tools need a Java runtime. If an `fpp-*` tool complains about the Java version,
    unset `JAVA_HOME` so that the runtime bundled with the tools is used:

    ```bash
    unset JAVA_HOME
    ```

## Or open it in a dev container

The repository has a [dev container](https://containers.dev) (`.devcontainer/`): Ubuntu
24.04, as CI runs on, with the compiler and the 32-bit runtime (for `cmake.bits: 32`). It
can be opened in VS Code (*Dev Containers: Reopen in Container*), in GitHub Codespaces or
with the `devcontainer` CLI. When it is created, `.devcontainer/post-create.sh` fetches
the submodules (and googletest, for the C++ unit tests) and installs the toolkit and the F´
tools into `/opt/venv`, which is first on `PATH`. Nothing else is needed: `fprime-wsts`,
`fprime-util`, `pytest` and the [MCP server](../user-guide/agents.md#the-mcp-server) of
`.mcp.json` work from the first terminal. Port 5000, the GDS's browser GUI
(`fprime-wsts run --gds-gui`), is forwarded.

The container holds the toolkit only. To simulate your own flight project, clone it inside
the container or add a mount for it (`mounts` in `devcontainer.json`).

## Where your projects go

Your simulation is a git repository of its own, a **simulation project**, that holds the flight
software it simulates as a submodule, at the tag you choose. `fprime-wsts init` creates it. The rest
of this guide (and the [agent skills](../user-guide/agents.md)) assumes this layout:

```
work/
  fprime-wsts/          # this repository: its virtual environment has the fprime-wsts command
  my-mission-sim/       # your simulation project (created in the walkthrough)
    flight/my-mission/  # your flight project, a submodule at a release: never written to
    lib/fprime-wsts/    # the toolkit, a submodule too
```

To simulate flight code you are changing, point the project at
[a checkout of your own](../user-guide/simulation-project.md#develop-flight-software-against-the-simulation).

The guide's commands on your own project are run from `work/`, with the virtual environment
active (`. fprime-wsts/venv/bin/activate`).

The simulation project builds against its own submodule of the toolkit, which
`fprime-wsts init` adds at the commit of the checkout it runs from. Generated files point
into that submodule, not at `../fprime-wsts`, so they are the same on every machine, and
the project keeps building against the toolkit version it pins when this checkout moves
on. Any `fprime-wsts` on your path hands a command on such a project to the pinned toolkit
([Simulation project](../user-guide/simulation-project.md#the-toolkit-submodule)).

The simulated build uses the F´ framework that your flight project's `settings.ini`
names, not the toolkit's own, and works with **F´ v4.4 and v4.3**: the toolkit is developed on v4.4.2, and
its examples are also built and tested on v4.3.0. `fprime-wsts` warns when a project is on another release.
Older releases may not compile, and newer ones are not tested.

### Flight software on F´ v4.3

Each F´ release has its own FPP tools, and its build refuses those of another. For a project on
v4.3, install the tools that the project pins, in a virtual environment of their own, in place of
those of `lib/fprime`:

```bash
python3 -m venv venv-v4.3 && . venv-v4.3/bin/activate
```

```bash
pip install -r ../my-mission/lib/fprime/requirements.txt -e ./python
```

The path is that of the F´ checkout of your flight project. `fprime-wsts generate` also needs a Java
runtime on the `PATH`, which the FPP tools of v4.3 do not bring with them
(`sudo apt install default-jre-headless`).

Two things differ from v4.4:

- `Os::RawTime` always reads the wall clock: v4.3 has no other source for it on Linux.
- The GDS of v4.3 cannot merge dictionaries in which two elements of a system use the same name, as two
  that instantiate the same subtopology do, and of the [`merge` options](../systems.md#running-a-system)
  it only knows `--permissive`. Leave one of the elements out with
  [`gds: false`](../systems.md#elements-the-gds-does-not-decode).

## Next

[Run the example](first-simulation.md) to see a complete simulation before you build your own.
