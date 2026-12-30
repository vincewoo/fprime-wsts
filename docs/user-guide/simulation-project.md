# 2. Create a Simulation Project

Everything you write for the simulation (manifests, device models, surrogates, scenarios,
tests) is source code. Keep it in a **simulation project**, a git repository of its own that
names the version of the flight software it simulates. The flight project stays exactly as it is.

## Start one from a release of the flight software

Give `init` the flight project's repository and the tag to simulate:

```bash
fprime-wsts init https://github.com/my-org/my-mission.git --ref v1.2.0
```

Without `--ref` it takes the latest tag. It creates `my-mission-sim` in the current directory
(or `--output DIR`):

```
my-mission-sim/               # the simulation project: its own git repository
  flight/my-mission/          # the flight project: a git submodule at v1.2.0, only read
    settings.ini
    lib/fprime/               # the F´ version that release uses
    MyDeployment/
      Top/
  lib/fprime-wsts/            # the toolkit: a git submodule
  .claude/skills/             # links to the toolkit's agent skills
  wsts.yaml                   # project: flight/my-mission
  .gitignore
  wsts-catalog.yaml           # your surrogates (when you have some)
  library.cmake               # builds the modules below (when you have some)
  Models/                     # device models (plain C++)
  Surrogates/                 # project surrogates (F´ components)
  scenarios/                  # scenario files
  tests/                      # pytest tests against the running simulation
```

`init` surveys the flight project, prints what it found, and writes a starter `wsts.yaml` for one
deployment, or a manifest per deployment and a `wsts-system.yaml` for several (`--deployment NAME`
picks some). What it could work out is filled in, with the reason in a comment:

| In the starter | Worked out from |
|---|---|
| `keep`, or `ground_relay` | The byte stream driver wired to the ground stack |
| `main` | The `extern "C"` entry points, when there is no `main()`. An argument other than the host and port is given as `0` or `""`, and marked for you to check |
| `substitute` | Register interface components, and drivers on F´'s buffer driver interface (SpaceWire) |
| `shims: [vxworks]`, `[zephyr]` | Project code that calls the VxWorks kernel or [Zephyr](../zephyr.md) without a guard |
| `shims: [cortex-m]` | A main loop that sleeps with the instruction `wfi` ([without an operating system](../samd.md)) |
| `cmake.stub_variants` | Modules that need the target's SDK and have a variant without it under `if (BUILD_TESTING)` |
| `links` and `ids` of a system | The two ends of a hub, and the opcode the command splitter is configured with |
| `config/` and `library.cmake` | Flight's command dispatcher table is too small for the simulation's commands too: a copy of its configuration header with a larger one, for the simulated build only |

`substitute`, `shims` and `cmake.stub_variants` come from a trial generation, and are written only if
it succeeds with them (`--no-trial` skips it). What only you know is marked `TODO`, including
headers and libraries that the build needs and this machine lacks. The device models are listed as
a comment: a first run does not need them. `init` never writes over a file that exists, and
never writes into the flight project.

Add `--models` and every bus endpoint also gets a device model to start from (`Models/`, as
[`new-model`](device-models.md#start-one-with-new-model) writes one), named in the manifest:
the first build then runs with every endpoint answering, and you give each model its device's
behaviour as you go.

Commit it. `init` stages only the submodules, so add the rest too:

```bash
git -C my-mission-sim add . && git -C my-mission-sim commit -m "Simulation of my-mission v1.2.0"
```

One commit now names the flight software, F´, the toolkit and the manifests that go together, and
one command gets all of it on another machine or in CI:

```bash
git clone --recurse-submodules <url of my-mission-sim>
```

## Move to another version of the flight software

```bash
fprime-wsts flight my-mission-sim --ref v1.3.0
```

This fetches the flight repository and checks its submodule (and the F´ and libraries in it) out at
the tag. A branch or a commit works too. Then build, run, and commit the new version:

```bash
fprime-wsts build my-mission-sim/wsts.yaml
```

```bash
git -C my-mission-sim add -u && git -C my-mission-sim commit -m "Simulate my-mission v1.3.0"
```

The build sees that the version changed and configures again, so that the dictionary names the new one.
`fprime-wsts flight my-mission-sim` alone prints the version in use. A system can have each computer
at a version of its own: [Computers on different flight software
versions](systems.md#computers-on-different-flight-software-versions). When the new version adds,
renames or removes hardware, `generate` reports it; the [`wsts-sync` agent skill](agents.md) works
through the changes.

## Develop flight software against the simulation

To simulate flight code you are changing, point the simulation project at your own checkout, your
**sandbox**:

```bash
fprime-wsts flight my-mission-sim --sandbox ~/work/my-mission
```

Every command now reads the flight project there, uncommitted changes included, and says so. Edit,
`fprime-wsts build`, run. Nothing in the simulation project changes: the choice is kept in
`.wsts-local.json`, which git ignores, so it affects this machine only. Go back to the version the
project names with:

```bash
fprime-wsts flight my-mission-sim --pinned
```

Generated output has paths to the flight project in it. If you [check it in](#generated-output-ignore-it-or-check-it-in),
go back with `--pinned` and generate again before you commit.

## Use a checkout beside it instead

If everyone who uses the simulation develops the flight software too, a submodule may only be in
the way. Give `init` a directory, and the simulation project refers to that checkout and pins no
version of it:

```bash
fprime-wsts init my-mission          # writes my-mission-sim beside it, with project: ../my-mission
```

Everyone then needs the flight project checked out in the same place. To pin a version of a checkout
you already have, add `--ref`: `fprime-wsts init my-mission --ref v1.2.0`.

Or start by hand, with just the manifest:

```yaml title="my-mission-sim/wsts.yaml"
project: ../my-mission        # the flight project root, relative to this file
deployment: MyDeployment      # the directory containing Top/, relative to the flight project
```

That is enough for a first `fprime-wsts generate`. The next step adds what your survey
found.

## How the simulation project is built

`project:` makes the manifest's directory a standalone simulation project. It is an F´
**library** of its own:

- The generated deployment lists it under `library_locations`, and F´ includes its
  `library.cmake`, which adds each of its modules.
- Modules are named, and headers included, relative to its root: `Surrogates/SimFpga` is
  the module `Surrogates_SimFpga`, with header `Surrogates/SimFpga/SimFpga.hpp`.

You need `library.cmake` once the project has modules of its own:

```cmake title="my-mission-sim/library.cmake"
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Models")
# add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Surrogates/SimFpga")

# Configuration overrides for the simulated build go in a directory of their own
# add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/config")
```

!!! info "Paths in the manifest"

    Paths to **flight** things (`deployment`, `sources`, `main.sources`,
    `cmake.*_subdirectories`, `libraries`) are relative to the flight project root.
    Paths to **simulation** things (`catalogs`, `output`, `cmake.include`, `run.env`
    files) are relative to the simulation project.

## The toolkit submodule

A simulation project pins the toolkit it is built with: a git submodule at
`lib/fprime-wsts`. `init` adds it (pass `--no-submodule` not to) at the commit of the
`fprime-wsts` it runs from. A checkout is cloned from itself, with its `origin` as the
submodule's URL. A package installed with pip knows the commit it was built from, and
clones that from GitHub. The simulation project becomes a git repository first if it is not
in one.

`init` warns when the pinned commit is not on a branch of the remote, or when the checkout
has uncommitted changes the submodule does not have: push the commit first, or others
cannot check the submodule out. The toolkit's own submodules (`lib/fprime`,
`lib/fprime-vxworks`) are not checked out in it: the simulated build uses the flight
project's framework.

What the submodule changes:

- **Generated files point into the project.** `library_locations`, the toolkit's modules
  and the shims' include directories are written relative to the generated directory, as
  `../../lib/fprime-wsts`, wherever the toolkit is checked out on a machine. Generated
  output that is checked in is the same everywhere.
- **The pinned toolkit runs the commands on the project.** `generate`, `build`,
  `check-host`, `report`, `run`, `status`, `ctl` and `scaffold`, given a path in a
  directory with a `lib/fprime-wsts`, are run by that toolkit's Python package, in the
  same Python environment (a line on stderr says so). The Python half of the toolkit then
  always matches the C++ half it generates for, whichever `fprime-wsts` is on your path.
  The pytest plugin runs in pytest's own process and cannot do this: it warns when the
  installed package is not the pinned one. For tests, install the pinned one:

    ```bash
    pip install -e my-mission-sim/lib/fprime-wsts/python
    ```

- **Its [agent skills](agents.md) are the project's.** `init` links them in `.claude/skills`, so that
  Claude Code started in the project finds them, at the version the project pins.
- **Updating the toolkit is a commit.** Move the submodule (to `origin/main`, or to the tag
  of a release) and regenerate:

    ```bash
    git -C my-mission-sim/lib/fprime-wsts fetch && git -C my-mission-sim/lib/fprime-wsts checkout origin/main
    ```

    ```bash
    fprime-wsts generate my-mission-sim/wsts.yaml
    ```

In a clone made without `--recurse-submodules`, check the submodules out with
`git submodule update --init --recursive`. Until then
every command on the project stops and says so.

A project without the submodule (made with `--no-submodule`, or before `init` added it)
is generated by whichever `fprime-wsts` runs, with paths to that checkout. Add the
submodule by hand to pin it:

```bash
git -C my-mission-sim submodule add https://github.com/vincewoo/fprime-wsts.git lib/fprime-wsts
```

A project that is an element of a larger system is built with the toolkit the system's project pins:
[Another simulation project as an element](systems.md#another-simulation-project-as-an-element).

## Generated output: ignore it or check it in

`fprime-wsts generate` writes the overlay project to `wsts/<Deployment>/` inside the
simulation project. It is a build artifact, and there are two reasonable ways to treat it:

=== "Ignore it (simplest)"

    ```gitignore title="my-mission-sim/.gitignore"
    # Generated simulated deployments
    /wsts/
    # Run output
    wsts-logs/
    *.wsts-rec.jsonl
    ```

    Everyone regenerates before building.

=== "Check it in"

    Reviewers see exactly what changes in the simulated deployment when the flight
    topology or the manifest changes. CI keeps it honest:

    ```bash
    fprime-wsts generate my-mission-sim/wsts.yaml --check
    ```

    `--check` writes nothing and exits 1 when the checked-in output is out of date. The
    repository's own example works this way. Machine-specific files (`wsts-host.json`,
    `wsts-host.md`) are never compared and should stay ignored.

## Alternative: inside the flight project

Simulation code can also live in the flight project, with the manifest next to the
deployment and no `project:` key. It is then built like any other project module, and the
overlay goes to `wsts/<Deployment>` in the flight project. Use this when the flight team
owns the simulation and wants it versioned with the flight code. A model module that
nothing in the flight build references then needs `cmake.extra_subdirectories: [Models]`.

## Next

[3. Write the manifest](manifest.md).
