# Installation

## Requirements

| | |
|---|---|
| Operating system | Linux (the simulated deployment uses the F´ Linux/POSIX OS layer) |
| Build tools | git and a C++ compiler (GCC or Clang); CMake and Ninja are installed with the F´ tools below |
| Python | 3.10 or later, with `venv` and the development headers |
| F´ | The checkout your flight project has, on v4.1 to v4.4 |

On Ubuntu or Debian:

```bash
sudo apt install build-essential git python3-dev python3-venv
```

No target toolchain is needed: not for a Linux flight deployment, and not for a VxWorks one.

## Install with pip

In a virtual environment, one command installs `fprime-wsts` and the F´ tools (`fprime-util`,
`fprime-gds`, the FPP tools) of F´ v4.4:

```bash
python3 -m venv venv && . venv/bin/activate
```

```bash
pip install "fprime-wsts[fprime] @ https://github.com/vincewoo/fprime-wsts/archive/refs/tags/v0.2.0.tar.gz#subdirectory=python"
```

If you have an environment that you build your flight software in, activate that one and leave
`[fprime]` out. It has the F´ tools already, at the versions your F´ release needs:

```bash
pip install "fprime-wsts @ https://github.com/vincewoo/fprime-wsts/archive/refs/tags/v0.2.0.tar.gz#subdirectory=python"
```

Check that it worked:

```bash
fprime-wsts --help
```

You can go straight to [your own flight project](../user-guide/simulation-project.md). The package has
everything a simulation is built from. `fprime-wsts init` adds the toolkit to your simulation project as
a git submodule, at the commit the package was built from.

The command installs release v0.2.0. To update, run it with the tag of a newer
[release](https://github.com/vincewoo/fprime-wsts/releases). That changes the command on your path. Each simulation project stays on
[the toolkit it pins](../user-guide/simulation-project.md#the-toolkit-submodule) until you move that.

For what has been merged since the release, put `main` or a commit in the address, as in
`.../archive/main.tar.gz#subdirectory=python`, and add `--no-cache-dir --force-reinstall --no-deps` when you
update: pip may otherwise reuse the archive it downloaded before. v0.1.0 cannot be installed this way: clone
it, as below.

!!! warning "FPP tools and Java"

    The FPP tools need a Java runtime. If an `fpp-*` tool complains about the Java version,
    unset `JAVA_HOME` so that the runtime bundled with the tools is used:

    ```bash
    unset JAVA_HOME
    ```

## Or clone the repository

Clone it to run the [example](first-simulation.md), or to work on the toolkit. The
[agent skills](../user-guide/agents.md) do not need a clone: `fprime-wsts init` sets them up in your simulation
project. Take its submodules (`lib/fprime` and `lib/fprime-vxworks`) too:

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

Then install it into a virtual environment, in editable mode, with the F´ tools at the versions
that `lib/fprime` pins:

```bash
python3 -m venv venv && . venv/bin/activate
```

```bash
pip install -r lib/fprime/requirements.txt -e ./python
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
  venv/                 # the virtual environment with the fprime-wsts command
  my-mission-sim/       # your simulation project (created in the walkthrough)
    flight/my-mission/  # your flight project, a submodule at a release: never written to
    lib/fprime-wsts/    # the toolkit, a submodule too
```

To simulate flight code you are changing, point the project at
[a checkout of your own](../user-guide/simulation-project.md#develop-flight-software-against-the-simulation).

The guide's commands on your own project are run from `work/`, with the virtual environment
active (`. venv/bin/activate`, or `. fprime-wsts/venv/bin/activate` with a clone).

The simulation project builds against its own submodule of the toolkit, which
`fprime-wsts init` adds at the commit of the package or checkout it runs from. Generated files
point into that submodule, so they are the same on every machine, and the project keeps
building against the toolkit version it pins when you update the installed one. Any
`fprime-wsts` on your path hands a command on such a project to the pinned toolkit
([Simulation project](../user-guide/simulation-project.md#the-toolkit-submodule)).

The simulated build uses the F´ framework that your flight project's `settings.ini`
names, not the toolkit's own, and works with **F´ v4.1 to v4.4**. The toolkit is developed on v4.4.2, and
its examples are also built and tested on v4.3.0. On v4.2.0 and v4.1.1 the C++ unit tests run, and F´'s own `Ref`
deployment is converted, built and run with the GDS. `fprime-wsts` warns when a project is on another release.
Older releases may not compile.

F´'s development branch (`devel`), which the next release comes from, is tested at
[one commit](https://github.com/vincewoo/fprime-wsts/blob/main/tests/release/prepare.sh): the C++ unit tests, and the
Mission example with its end-to-end tests. Later commits may need changes here.

<a id="flight-software-on-f-v43"></a>

### Flight software on F´ v4.3 or before

Each F´ release has its own FPP tools, and its build refuses those of another. For a project on
v4.3, v4.2 or v4.1, install the tools that the project pins, in a virtual environment of their own, in place of
those of `lib/fprime`:

```bash
python3 -m venv venv-flight && . venv-flight/bin/activate
```

```bash
pip install -r my-mission/lib/fprime/requirements.txt "fprime-wsts @ https://github.com/vincewoo/fprime-wsts/archive/refs/tags/v0.2.0.tar.gz#subdirectory=python"
```

The path is that of the F´ checkout of your flight project. `fprime-wsts generate` also needs a Java
runtime on the `PATH`, which the FPP tools before v4.4 do not bring with them
(`sudo apt install default-jre-headless`).

A system can have [computers on v4.3 and v4.4](../user-guide/systems.md#mixing-f-v43-and-v44).

Two things differ from v4.4:

- `Os::RawTime` always reads the wall clock, since the releases before have no other source for it on Linux.
- In v4.1 the command dispatcher's table has room for 100 commands, which the simulation's own may not fit in.
  `init` gives the simulated build a larger one, and `generate` says when it is too small.

### Flight software on F´'s development branch

Install the tools that the project pins, as above. No Java is needed. The FPP tools of this branch (FPP 4) have no
`fpp-to-json`: `fprime-wsts` reads the model with the Python package `fprime-fpp-python` in its place, which F´'s
`requirements.txt` installs. `fprime-wsts` has to be in the same virtual environment, or it says that the package is missing.

## Next

[Run the example](first-simulation.md), from a clone, to see a complete simulation before you build your own.
Or start on [your own flight project](../user-guide/simulation-project.md).
