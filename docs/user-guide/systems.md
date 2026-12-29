# Multi-Computer Systems

A flight system of two or three computers is simulated as one **system**: each computer's
deployment is converted as usual and runs as its own process, and WSTS carries the links
between them. One command starts the whole system, one GDS operates it, one client
controls it.

```mermaid
flowchart LR
  gds["F´ GDS<br/>merged dictionary"]:::external
  subgraph run["fprime-wsts run &lt;system&gt;"]
    direction LR
    subgraph cdh["Cdh process"]
      cfsw["Flight code<br/>CmdSplitter, GenericHub"]:::flight
      cdrv["hubDriver<br/>Wsts.SimByteStream"]:::toolkit
    end
    subgraph pay["Payload process"]
      pfsw["Flight code<br/>GenericHub, managers"]:::flight
      pdrv["hubDriver<br/>Wsts.SimByteStream"]:::toolkit
    end
  end
  client["Tests through WstsSystem"]:::user

  gds <-->|"real ground link"| cfsw
  cfsw <--> cdrv
  pfsw <--> pdrv
  cdrv <-->|"link 'hub'"| pdrv
  client <--> cdh
  client <--> pay

  classDef flight fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d
  classDef toolkit fill:#dcfce7,stroke:#15803d,color:#052e16
  classDef user fill:#f3e8ff,stroke:#7e22ce,color:#3b0764
  classDef external fill:#f1f5f9,stroke:#64748b,color:#0f172a,stroke-dasharray:4 3
  style run fill:none,stroke:#94a3b8,color:#475569
  style cdh fill:none,stroke:#94a3b8,color:#475569
  style pay fill:none,stroke:#94a3b8,color:#475569
```

**The cut is below the hub.** Hubs, command splitters, framing and buffer handling are
flight code and run unchanged; only the byte stream driver at each end of the physical
link (a UART, `Drv.TcpClient`, `Drv.TcpServer`, `Drv.Udp`) is replaced. A fault on the
link therefore exercises the flight software's real handling of a bad link.

## The system manifest

Write a deployment manifest per computer as in the [walkthrough](manifest.md), then join
them:

```yaml title="my-mission-sim/wsts-system.yaml"
system: Mission
ground: cdh                              # the GDS connects to this element (default: the first)

elements:
  cdh:
    manifest: cdh.yaml                   # relative to this file; may be in another project (below)
    ids: [0x00000000, 0x1FFFFFFF]        # IDs routed to this element (optional)
    bridge: tcp:50100                    # default: the manifest's, else 50100, 50101, ...
  payload:
    manifest: payload.yaml
    ids: [0x20000000, 0x2FFFFFFF]        # e.g. the opcodes the command splitter forwards

links:
  - name: hub                            # faults are addressed by this name
    a: cdh.hubDriver                     # <element>.<instance>
    b: payload.hubDriver
```

**Links.** Naming a byte stream driver instance in a link is enough to have it simulated:
the catalog's surrogate if it has one, otherwise `Wsts.SimByteStream` (the report says
"chosen by link"). What flight software sends on one end is delivered on the other. Link
ends cannot be under `keep`, and cannot also have a device model. A link may also be a
`kind: gpio` or `kind: datagram` link, a `kind: bus` link (one master, several boards; see
below), end at a project surrogate with ports of its own shape
(`bytestream_endpoint: true` or `gpio_endpoint: true` on its `substitute` entry), or, for a
gpio link, end at a pin a model drives that the element's manifest lists under
`gpio_endpoints`: see [Links](../systems.md) in the reference.

**A multi-drop line.** One master and several boards on a shared wire (RS-485 and the like)
is a `kind: bus` link, with the boards as a list:

```yaml
links:
  - name: pwrbus
    kind: bus
    a: host.busUart                      # the master
    b: [nodeA.uart, nodeB.uart, nodeC.uart]  # one element each
    wait: all                            # run waits for every board; `any`: for one of them
```

Every board hears what the master sends and filters by address itself; the master hears
every board, and boards do not hear each other. A board that is absent or stopped is silent,
so the master's flight code sees its real timeouts. Each board is a link of its own named
`pwrbus.nodeA`, ..., which faults address (`system.fault_set("pwrbus.nodeB", "drop")`
silences board B alone) and `status` counts. Drive-enable timing is not modelled: see [Bus links](../systems.md#bus-links-multi-drop) in the reference, and
[`examples/multidrop-sim`](https://github.com/vincewoo/fprime-wsts/tree/main/examples/multidrop-sim)
for a host and three boards.

**The speed of a link.** By default what is sent has arrived at once. Give a link the rate and
latency of the real line to test time-outs and throughput margins:

```yaml
links:
  - name: hub
    a: cdh.hubDriver
    b: payload.hubDriver
    baud: 115200                         # 10 bits a byte, unless bits_per_byte says otherwise
    latency_ms: 2.5
```

Messages then wait for the ones before them and arrive when their last byte would. On a bus with
a `baud`, two ends that send at once garble each other. `system.set_link_timing("hub",
baud=9600)` changes it during a run, and `fprime-wsts status` and the `<link>_Load`, `_Queue`,
`_Lost` and `_Collisions` channels show how the line is used. In lockstep all of it is the same in
every run. See [Link timing](../systems.md#link-timing) in the reference.

A link with an end that is not in its element's topology (a flight branch without that
driver) is left out, with a warning: the element without the end has nothing for it, and the
other keeps its driver's surrogate with nothing on its endpoint, as if the other computer
were off. `wsts-system.json` lists it under `skipped_links` and not under `links`, so a run
does not wait for it to come up. `fprime-wsts generate --strict` makes it an error.

**ID windows.** `ids` is the range of IDs that flight software routes to an element. Each
element's `wstsControl` is placed inside its window, so its commands are routed to it
like any other, and stay distinct in the merged dictionary. Without `ids`, each sits just
above its element's flight IDs.

## Computers on different flight software versions

A tag belongs to one checkout of flight software, not to the system: every element's manifest names its
own `project`, so each computer can be simulated at the release it flies. Keep one submodule per
version, and one manifest per computer:

```
my-mission-sim/
  flight/cdh-fsw/             # submodule at v1.2.0
  flight/payload-fsw/         # submodule at v3.1.0
  lib/fprime-wsts/            # submodule: the toolkit, for the whole system
  cdh.yaml                    # project: flight/cdh-fsw
  payload.yaml                # project: flight/payload-fsw
  wsts-system.yaml            # both elements, and the links between them
```

**Set it up.** Give `init` every repository, and a `--ref` for each in the same order:

```bash
fprime-wsts init https://github.com/my-org/cdh-fsw.git https://github.com/my-org/payload-fsw.git \
    --ref v1.2.0 --ref v3.1.0 --output my-mission-sim
```

It adds the submodules, surveys the deployments, and writes a manifest for each computer and the
`wsts-system.yaml` that joins them, with the hub link when it finds its two ends. Without `--ref`, each
is taken at its latest tag. Settle each `TODO`, build, and commit: one commit then names the version of
every computer.

**One repository, two versions.** When the computers come from the same repository, give it to `init`
once: they all start at the same version, from one submodule. Then give a computer its own:

```bash
fprime-wsts flight my-mission-sim --element payload --ref v3.1.0
```

`payload` is the element's name in `wsts-system.yaml`. As it shared a checkout, it gets a submodule of its
own, `flight/my-mission-payload`, and `project:` in its manifest is changed to name it. The other
computers stay as they were.

**Move one computer to another version** with the same command. `fprime-wsts flight my-mission-sim` lists the
version of each computer. The next build sees the change and configures every element again, so
that their dictionaries name the versions they were built from and can be merged.

```bash
fprime-wsts build my-mission-sim/wsts-system.yaml
```

**Add a computer** to the system, or to a project of one computer, later: see
[below](#adding-a-computer).

To develop one computer's flight software against released versions of the others, use
`--element payload --sandbox DIR`, and `--element payload --pinned` to go back.

**What has to agree:**

- **F´ may differ, within what the toolkit builds with** (v4.1 to v4.4; of mixed systems only v4.3 with v4.4 has been run). See
  [below](#mixing-f-v43-and-v44) for what that takes. Different versions of the flight software itself
  do not prevent the merge of the dictionaries.
- **The computers must understand each other.** The link carries what each version sends, as in
  flight: two releases with different port types or hub connections fail here as they would there.

### Mixing F´ v4.3 and v4.4

The Mission example has been run with either computer on v4.3.0 and the other on v4.4.2. Three things
differ from a system on one release.

**1. Both flight projects must serialize sizes the same way.** By default they do not: `FwSizeStoreType`,
the type F´ writes the length of a string or buffer with, is a `U16` in v4.3 and a `U64` in v4.4.
`Svc.GenericHub` discards messages it cannot read without an event, so with the defaults both computers run,
the link is up, and nothing crosses it. The flight computers would do the same. Choose one type for both, in
the configuration of the flight projects. For the project on v4.3, copy
`default/config/FpConfig.fpp` of its F´ into its configuration module, list it under
`CONFIGURATION_OVERRIDES`, and change one line:

```
dictionary type FwSizeStoreType = FwSizeType
```

`fprime-wsts build` and `run` compare the integer types in the dictionaries of linked computers and warn when
they differ. A link that carries a protocol of your own, and not F´'s, is not affected.

**2. Each computer is built with the F´ tools of its release.** Make a virtual environment for each.
Install `fprime-wsts` with the tools of v4.4 ([Installation](../getting-started/installation.md)), whichever
computer is on it: the GDS of v4.4 has been tested with either as the ground computer. The other environment
needs only the tools:

```bash
python3 -m venv venv-v4.3
```

```bash
venv-v4.3/bin/pip install -r my-mission-sim/flight/payload-fsw/lib/fprime/requirements.txt
```

The path is that of the F´ checkout of that computer's flight project. Then name the environment when you
build:

```bash
fprime-wsts build my-mission-sim/wsts-system.yaml --tools payload=venv-v4.3
```

`generate` reads both projects with the FPP tools on your path, and notes that they are not those one of
them pins. In the example, the tools of either release gave the same result.

**3. The system manifest says that the versions may differ,** for the GDS to have both computers'
dictionaries:

```yaml
merge: [--permissive]
```

Definitions the two releases only word differently are then taken as one. Where values would be decoded
differently, the merge still stops and names the type. Or leave the other computer out of the GDS with
[`gds: false`](../systems.md#elements-the-gds-does-not-decode).

## Adding a computer

`fprime-wsts add-element` adds a computer to a simulation project you already have:

```bash
fprime-wsts add-element my-mission-sim https://github.com/my-org/radio-fsw.git --ref v1.0.0
```

It clones the flight software as a submodule at that tag (without `--ref`, the latest), surveys its
deployment as `init` does, writes a starter manifest for it (`radio.yaml`), and adds the element to
`wsts-system.yaml`. If a hub driver without a link is left on each side, and only one, it links the two.
Otherwise a `TODO` under `links` lists the byte stream drivers to choose from. Your manifests are edited,
not written again: comments and layout stay. Then settle each `TODO` and build.

| To add | Command |
|---|---|
| A computer with a repository of its own | `fprime-wsts add-element SIM <URL> --ref v1.0.0` |
| Another deployment of the repository you simulate, at the same version | `fprime-wsts add-element SIM` |
| The same, at a version of its own | `fprime-wsts add-element SIM --ref v3.1.0` |
| Another computer that runs a deployment you simulate, such as one more board on a bus | `fprime-wsts add-element SIM --deployment Board --name nodeD` |
| A computer from a checkout beside the project, used in place | `fprime-wsts add-element SIM ../radio-fsw` |

Name the deployment with `--deployment` when several are left to choose from, and the element with
`--name`. `--models` starts a device model for each bus endpoint.

**From one computer to a system.** When the project has only a `wsts.yaml`, the command writes a
`wsts-system.yaml` with both computers. `wsts.yaml` stays as it is, and becomes the first element's manifest.
Build and run the system from then on.

**The GDS.** An element is given [`gds: false`](../systems.md#elements-the-gds-does-not-decode) when its
dictionary cannot be merged with the others': it has the same flight IDs as another element, or a
different F´ version. The entry says which.

**A project with an older toolkit.** Commands on a simulation project are run by the toolkit it pins. If
that one does not have `add-element` yet, move `lib/fprime-wsts` to a newer version first.

## Another simulation project as an element

What your computer talks to may be simulated already: a radio, an instrument or a payload with F´
flight software and an fprime-wsts simulation project of its own. Make it an **element** of your
system rather than a device model, and join the two at the drivers that face each other. Its flight
software then runs as in flight, with the manifest, device models and surrogates it already has.

Keep its repositories as git submodules of your simulation project, so that one commit names the
versions that go together:

```
my-mission-sim/               # your simulation project
  lib/fprime-wsts/            # submodule: the toolkit, for the whole system
  wsts-system.yaml
  flight/my-mission/          # submodule: your flight project
  wsts.yaml                   # project: flight/my-mission
  elements/
    radio/                    # submodule: the radio's flight project
    radio-sim/                # submodule: its simulation project
      wsts.yaml               # project: ../radio
```

```bash
git -C my-mission-sim submodule add <url of radio> elements/radio
```

```bash
git -C my-mission-sim submodule add <url of radio-sim> elements/radio-sim
```

```bash
git -C my-mission-sim submodule update --init --recursive
```

```yaml title="my-mission-sim/wsts-system.yaml"
system: MissionWithRadio
ground: main
elements:
  main: wsts.yaml
  radio:
    manifest: elements/radio-sim/wsts.yaml
    gds: false
links:
  - {name: radioLink, a: main.radioUart, b: radio.hostUart}
```

`project:` in the radio's manifest is relative to that manifest, so place its two repositories
relative to each other as they are elsewhere. When both are in one repository, or its simulation
project has the flight project as a submodule, there is one submodule to add. Projects beside yours
(`manifest: ../radio-sim/wsts.yaml`) work too, but then your repository does not pin their versions.

What each element is built with:

| Dependency | Which one is used |
|---|---|
| F´ and F´ libraries | The element's own, named by its flight project's `settings.ini`. Each element is a separate build, so versions may differ |
| fprime-wsts | Your project's `lib/fprime-wsts`, for every element: both ends of a link need the same message format. The radio's own submodule is used only when the radio is run by itself, and need not be checked out for the system. `generate` prints a note when the two are at different commits |
| Python packages and FPP tools | Those of your environment, for every element. `generate` warns when an element's F´ pins other FPP tools; `fprime-wsts build --element` can build each element from an environment of its own |

- **`gds: false`** leaves the radio's dictionary out of the GDS. Use it when the radio's telemetry and
  commands do not reach the ground under their own IDs, and when the F´ versions differ (the GDS cannot
  merge those dictionaries). The ground element is given commands for the radio's faults and models
  instead ([Commanding an element the GDS does not reach](../systems.md#commanding-an-element-the-gds-does-not-reach)).
- **An element is one deployment.** A `wsts-system.yaml` cannot be an element: if the other project
  simulates several computers, list each of them and their links in your system manifest.
- **`dynamics` belongs to the system.** Plants named in an element's own manifest are not run in a
  system: repeat them in yours, with an `element` on each input and output.
- **What is left out.** A directory inside a simulation project that is another F´ project (it has a
  `settings.ini`) or another simulation project (it has a manifest with `project:`, a system manifest,
  or `lib/fprime-wsts`) is not read as part of it. To build on the modules of one, name it under
  `libraries.sim` ([reference](../reference.md#manifest-wstsyaml)).

## Generate, build, run

```bash
fprime-wsts generate my-mission-sim/wsts-system.yaml
```

writes one overlay per element under `wsts/Mission/` (`cdh/`, `payload/`), each with its
own report, and `wsts-system.json`. Elements may come from different flight projects and
target different platforms. Build each element (they are separate F´ builds), then run the
system directory:

```bash
fprime-wsts build my-mission-sim/wsts/Mission
```

```bash
fprime-wsts run my-mission-sim/wsts/Mission --gds-gui
```

`run` starts every element with its own bridge and logs (`wsts-logs/<element>/sim.log`),
waits until every link is connected, merges the dictionaries (ground element first) into
`wsts-logs/<System>Dictionary.json`, and starts one GDS on the ground element (with that
element's `run.gds_args`). Commands,
events and channels of every element are then available under their usual names:
`Payload.instrument.TAKE_SAMPLE`, `Cdh.wstsControl.SIM_PAUSE`,
`Payload.wstsControl.FAULT_SET`.

`--env NAME=VALUE` goes to every element and `--env payload.NAME=VALUE` to one.
`--scenario` and `--record` are per element (`--scenario payload=overtemp.jsonl`; a plain
`--record run.jsonl` records each element to `run.<element>.jsonl`), and `--bridge` applies
to single deployments only. For one file holding every element's recording, use
`--record-merged run.jsonl`, and replay it with `--scenario-merged run.jsonl`: each line of
the file carries its `element`, and the replay splits it back per element. An element can
still run alone with `fprime-wsts run <system>/<element>`; its links then stay down, as if
the other computer were switched off.

## Run a system in lockstep

```bash
fprime-wsts run my-mission-sim/wsts/Mission --stepped --duration 600 --record run.jsonl
```

steps every element together on one time base, as fast as the host computes (experimental;
[stepped time](../stepped-time.md#phase-4-what-is-built)). Ticks of all elements are taken in
the order of their simulated times, each when the ones before it have finished, and what a
link carries arrives at the receiver's next tick. Two runs give the same recordings, byte
for byte. `--duration` counts simulated seconds; without it the system runs until
interrupted, and pausing any element holds all of them. A plain `--scenario system.jsonl`
places actions on the system's time base:

```json
{"time": 1.0, "element": "payload", "op": "inject_bytes", "endpoint": "sensorUart", "text": "$TEMP,95.5\n"}
{"time": 2.0, "link": "hub", "op": "fault_set", "kind": "drop", "direction": "b_to_a"}
```

## Control a system

```python
from fprime_wsts.bridge import WstsSystem

with WstsSystem("my-mission-sim/wsts/Mission") as system:
    system["payload"].inject_text("sensorUart", "$TEMP,48.0\n")  # one element's WstsBridge
    system.fault_set("hub", "drop", direction="a_to_b")          # a link, by name
    system.fault_set("payload.hubDriver", "corrupt", arg=0xFF)   # or <element>.<endpoint>
    system.fault_clear("hub")
    system.pause(); system.resume(); system.set_rate(2.0)        # every element
    print(system.links_up(), system.status())

    system.reboot("payload")            # power-cycle one computer; the others go on
    system.set_stepped(True)            # lockstep
    system.step(seconds=2.0)            # every element to the same simulated time, finished
    system.set_stepped(False); system.resume()
```

A link is faulted at its `a` end: `a_to_b` is what that element sends, `b_to_a` what it
receives, `both` cuts the link. A bus by its name is faulted at its master (`host_to_boards`,
`boards_to_host`); `<bus>.<board>` at that board's end (`host_to_board`, `board_to_host`).

In pytest, `--wsts-system <dir> --wsts-gds` starts the system for the session, and the
`wsts_system` fixture is a `WstsSystem`:

```bash
D=my-mission-sim/wsts/Mission; pytest tests -p fprime_wsts.pytest_plugin --wsts-system $D --wsts-gds --dictionary $D/wsts-logs/MissionDictionary.json
```

Add `--wsts-stepped` to start the system in lockstep. It then stands still until a test calls
`wsts_system.step()`: commands are taken, but no reply crosses a link, no time-out runs down and
nothing reaches the GDS, so a test that only waits fails. To run tests written for real time in
lockstep too, step the system in the background while they wait, as the `conducted` fixture of
`tests/e2e-multidrop/conftest.py` does.

## Things to know

- **Time is per element, unless in lockstep.** Each has its own tick source, rate and tick
  count; in real time `pause` and `set_rate` on the system reach the elements one after
  another.
- **Pausing one element** stops its rate groups while the others run: a good test of how
  the rest of the system reacts to a computer that has gone quiet. What it sends from
  other threads (events through a hub, for instance) still arrives.
- **A computer that goes away and comes back** is a [reboot](reboots.md): the others keep running
  without it, and find it again as their flight software would. One computer can [switch another
  off and on](power.md#a-computer-on-a-supply).
- **Message boundaries are kept.** Each send is delivered whole to the other side, which a
  real UART or TCP stream does not guarantee, so missing framing does not show up. Give the link
  `merge_messages: true` to merge messages as TCP does ([Merging messages](../systems.md#merging-messages)):
  worth a run for any hub over TCP.
- **No link timing unless you give it** (`baud`, `latency_ms`, above). Bytes sent while the peer is not
  connected are lost. In lockstep a link's bytes arrive at the receiver's next tick.
- **A datagram link** (`kind: datagram`) keeps message boundaries by construction: one
  message is one datagram, and a send while the peer has not started goes nowhere (in
  lockstep it waits for it). It has no connection, so it never shows as "up".
- **Build both elements from the same checkout state.** The GDS refuses to merge
  dictionaries whose project versions differ (`-dirty` on one of them). That version is the
  simulation project's, so elements at [different flight software
  versions](#computers-on-different-flight-software-versions) do merge.

The full description is in the reference's [Systems](../systems.md) page.
