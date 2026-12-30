# Reference

The reference pages are the repository's own design and reference documents, published as
they are. Where the [user guide](../user-guide/index.md) explains how to do something,
these say exactly what each key, option and format does.

<div class="grid cards" markdown>

-   :material-file-cog-outline:{ .lg .middle } **[Manifest, CLI and formats](../reference.md)**

    ---

    Every manifest and system manifest key, the surrogate catalog, the command line,
    actions, fault kinds, scenario and recording lines, the bridge protocol, and
    `Wsts.SimControl`.

-   :material-sitemap:{ .lg .middle } **[Design](../design.md)**

    ---

    Goals, where the simulation is cut in, the runtime, how the transform works, the
    overlay project, and the roadmap.

-   :material-scale-balance:{ .lg .middle } **[Fidelity](../fidelity.md)**

    ---

    What a simulated deployment reproduces, what it does not, and how to choose a seam.

-   :material-lan:{ .lg .middle } **[Systems](../systems.md)**

    ---

    Several compute elements: links, ID windows, running and controlling a system.

-   :material-puzzle-outline:{ .lg .middle } **[Surrogates and device models](../surrogate-guide.md)**

    ---

    Writing models and surrogates in depth: simulators as components, clocks, project
    timers, register blocks, time units, DMA, mirrors.

-   :material-timer-outline:{ .lg .middle } **[Stepped time](../stepped-time.md), [snapshots](../snapshots.md), [dynamics](../dynamics.md)**

    ---

    How stepped time, snapshots and the coupling of dynamics simulators are designed, and
    what is built of each. [DARTS coupling](../darts.md) is a draft.

-   :material-swap-horizontal:{ .lg .middle } **[Converting other targets](../vxworks-conversion.md)**

    ---

    Converting a VxWorks deployment, and building on a host that lacks the target's
    toolchain. Flight code that calls the VxWorks kernel runs on the
    [VxWorks API shim](../vxworks-shim.md).

-   :material-chip:{ .lg .middle } **[Zephyr deployments](../zephyr.md)**

    ---

    Flight software for a microcontroller that runs Zephyr, unchanged on a workstation: what
    replaces its drivers, which calls to Zephyr work, and what is not covered.

-   :material-memory:{ .lg .middle } **[SAMD21 deployments](../samd.md)**

    ---

    Flight software for a microcontroller without an operating system: the main loop, what
    replaces the drivers of `fprime-samd`, and a project with drivers of its own.

</div>

## Quick reference

### Commands

The everyday ones; [the reference](../reference.md#command-line) has all of them, with every
option.

| Command | Purpose |
|---|---|
| `fprime-wsts survey [DIR]...` | List the deployments of flight projects and what each needs |
| `fprime-wsts init <flight project>` | Start a simulation project for a flight project |
| `fprime-wsts add-element <simulation project> [flight project]` | Add a computer to a simulation project |
| `fprime-wsts generate <manifest> [--check] [--json]` | Write (or check) the overlay project for a deployment or a system |
| `fprime-wsts check-host <dir or manifest>` | List what the build needs from this machine, before building |
| `fprime-wsts build [dir or manifest]` | Configure and build a deployment or a system |
| `fprime-wsts run [dir] [--gds \| --gds-gui] [--duration S] [--json]` | Run a built deployment or system |
| `fprime-wsts status [dir]` | Show where a run is |
| `fprime-wsts ctl <dir> <op> [field=value]...` | Send one action to a run |
| `fprime-wsts snapshot <dir> <path>` | Snapshot a run that keeps a journal |
| `fprime-wsts report [dir]` | Print a generated deployment's fidelity report |
| `fprime-wsts scaffold <Component>` | Write a surrogate with the ports of a driver, in the simulation project it is run in |
| `fprime-wsts new-model <Name> --kind KIND` | Start a device model |
| `fprime-wsts mcp` | Serve the simulation to an agent as MCP tools |

### Environment of a simulated deployment

The usual ones; the [full list](../reference.md#environment-variables-read-by-a-simulated-deployment)
is in the reference.

| Variable | Meaning |
|---|---|
| `WSTS_BRIDGE` | Bridge address, overriding the manifest |
| `WSTS_SCENARIO`, `WSTS_SCENARIO_MODE` | Scenario to load and start at start-up |
| `WSTS_RECORD` | File to record to from start-up |
| `WSTS_DIR` | Base directory for relative scenario and recording paths |
| `WSTS_LINK_DIR` | Directory of a system's link sockets (set by `fprime-wsts run`) |
