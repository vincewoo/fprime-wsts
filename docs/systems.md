# Systems of several compute elements

A flight system with two or three computers is simulated as one **system**: every
computer's deployment is converted as usual, each runs as its own process, and WSTS
carries the links between them. One command starts the whole system, one GDS operates
it, and one client controls it.

```mermaid
flowchart TB
  dict["Merged dictionary<br/>wsts-logs/MissionDictionary.json"]:::generated
  gds["F´ GDS"]:::external

  subgraph run["fprime-wsts run &lt;system&gt;"]
    direction LR
    subgraph cdh["Cdh process"]
      direction TB
      cfsw["Flight code<br/>CmdSplitter, GenericHub, comDriver"]:::flight
      cdrv["hubDriver<br/>Wsts.SimByteStream"]:::toolkit
      cbus["Wsts bus<br/>LinkByteStream model"]:::toolkit
      cbr["bridge tcp:50100"]:::toolkit
      cfsw <--> cdrv <--> cbus --- cbr
    end
    subgraph pay["Payload process"]
      direction TB
      pfsw["Flight code<br/>GenericHub, device managers"]:::flight
      pdrv["hubDriver<br/>Wsts.SimByteStream"]:::toolkit
      pbus["Wsts bus<br/>LinkByteStream model"]:::toolkit
      pbr["bridge tcp:50101"]:::toolkit
      pfsw <--> pdrv <--> pbus --- pbr
    end
  end

  client["Your tests and scripts<br/>through WstsSystem"]:::user

  dict --> gds
  gds <-->|"TCP, real ground link"| cfsw
  cbus <-->|"link hub<br/>Unix socket"| pbus
  cbr <--> client
  pbr <--> client

  classDef flight fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d
  classDef toolkit fill:#dcfce7,stroke:#15803d,color:#052e16
  classDef generated fill:#ffedd5,stroke:#c2410c,color:#431407
  classDef user fill:#f3e8ff,stroke:#7e22ce,color:#3b0764
  classDef external fill:#f1f5f9,stroke:#64748b,color:#0f172a,stroke-dasharray:4 3
  style run fill:none,stroke:#94a3b8,color:#475569
  style cdh fill:none,stroke:#94a3b8,color:#475569
  style pay fill:none,stroke:#94a3b8,color:#475569
```

Colours as in [design.md](design.md#reading-the-diagrams): 🟦 flight software, 🟩
fprime-wsts, 🟧 generated, 🟪 yours. In flight the two `hubDriver` instances are a
`Drv.TcpServer` (Cdh) and a `Drv.TcpClient` (Payload).

The repository's [example](../examples/README.md) is such a system: a ground-facing `Cdh`
deployment (VxWorks) and a `Payload` deployment (Linux) of the flight project
`examples/mission`, joined by an F´ `Svc.GenericHub` over Ethernet, with a
`Svc.CmdSplitter` routing commands by opcode. Its system manifest and the manifests of
both elements are in the simulation project `examples/mission-sim`.

## What is simulated, and what is not

The cut is below the hub. The hubs, the command splitter, any framing and the buffer
handling are flight code and run unchanged; only the byte stream driver at each end of
the physical link (a UART, `Drv.TcpClient`, `Drv.TcpServer`, `Drv.Udp`) is replaced. So a
fault on the link exercises the flight software's real handling of a bad link.

## The system manifest

Each element keeps an ordinary [deployment manifest](reference.md#manifest-wstsyaml). The
system manifest adds what makes them one system:

```yaml
system: Mission
ground: cdh                              # the GDS connects to this element (default: the first)
output: wsts/Mission                     # default: wsts/<system>, next to this file

elements:
  cdh:
    manifest: cdh.yaml                   # relative to this file; may be in another project
    ids: [0x00000000, 0x1FFFFFFF]        # IDs that reach this element (optional)
    bridge: tcp:50100                    # default: the manifest's, else tcp:50100, 50101, ...
  payload:
    manifest: payload.yaml
    ids: [0x20000000, 0x2FFFFFFF]

links:
  - name: hub
    kind: bytestream                     # the default; or datagram, gpio, bus
    a: cdh.hubDriver                     # <element>.<instance>
    b: payload.hubDriver
```

```bash
fprime-wsts generate examples/mission-sim/wsts-system.yaml
```

writes one overlay project per element under the output directory (`cdh/`, `payload/`),
each with its own fidelity report, and `wsts-system.json`, which describes the system to
the runner and the client. Elements may come from different flight projects and target
different platforms. An element may have a simulation project of its own, kept as a git
submodule: [Another simulation project as an element](user-guide/systems.md#another-simulation-project-as-an-element).

```mermaid
flowchart LR
  sys["wsts-system.yaml<br/>elements, links, ID windows"]:::user
  cman["cdh.yaml"]:::user
  pman["payload.yaml"]:::user
  cfl["Cdh deployment"]:::flight
  pfl["Payload deployment"]:::flight
  gen["fprime-wsts generate<br/>the transform once per element"]:::toolkit
  subgraph out["wsts/Mission/"]
    direction TB
    cov["cdh/ overlay project"]:::generated
    pov["payload/ overlay project"]:::generated
    sj["wsts-system.json"]:::generated
  end

  sys --> gen
  cman --> gen
  pman --> gen
  cfl --> gen
  pfl --> gen
  gen --> cov
  gen --> pov
  gen --> sj

  classDef flight fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d
  classDef toolkit fill:#dcfce7,stroke:#15803d,color:#052e16
  classDef generated fill:#ffedd5,stroke:#c2410c,color:#431407
  classDef user fill:#f3e8ff,stroke:#7e22ce,color:#3b0764
  style out fill:none,stroke:#94a3b8,color:#475569
```

### Links

A link joins a driver instance of one element to one of another. `kind` says what it
carries: `bytestream` (the default), a UART or socket connection, `gpio`, a discrete wire
between two pins, `datagram`, connectionless messages ([below](#datagram-links)), or `bus`,
one master and several boards on a shared line ([below](#bus-links-multi-drop)).
Naming an instance in a link is enough to have it simulated:

- if the catalog or the element's manifest already replaces it (a UART or GPIO driver, say),
  that surrogate is used;
- otherwise a bytestream link is replaced by `Wsts.SimByteStream` and a gpio link by
  `Wsts.SimGpio` (reported as chosen by `link`). This is how the socket drivers are
  handled: they are not in the catalog, because a deployment's ground link normally stays a
  real socket (`keep: [comDriver]`).

A `Wsts::LinkByteStream` model is attached to the endpoint at each end of a bytestream
link; a `Wsts::LinkGpio` model does the same for a gpio link. What flight software sends on
one side is delivered on the other: bytes for a bytestream link, a level for a gpio link
(what flight software at `a` writes arrives as an input level at `b`, where it fires the
pin's interrupt as a device-driven edge would). A gpio link is one direction: the reverse is
a second link with `a` and `b` swapped. Because the link is a model behind the bus:

- **faults** on either endpoint act on the traffic (`drop`, `corrupt`, `delay`,
  `duplicate`, per direction);
- each element's **recorder** sees the traffic (`src` is `link`). When a recording is
  replayed in `responses` mode, what the other element sent comes from the recording and
  live link traffic is ignored, as for any other model. What flight software sends still
  goes to the other element, which is running live, so a replaying element keeps its
  downlink through the link.

A link may also end at a project surrogate whose ports are not `send` and `recv` (a polled
UART, for instance) when it says so with `bytestream_endpoint: true`, on its `substitute`
entry or its catalog entry. It then has to serve its endpoint through the bus's byte stream
calls (`Bus::bindByteStream`, `Bus::byteStreamSend`), as `Wsts.SimByteStream` does.

A gpio link may likewise end at a project surrogate whose ports are not `gpioWrite` and
`gpioRead` (a driver that captures a pulse, for instance) when it says so with
`gpio_endpoint: true`. It then has to serve its endpoint through the bus's GPIO calls
(`Bus::bindGpio`, which receives the level that arrives, as `Wsts.SimGpio` does).

A gpio link may also end where there is no flight instance at all: at an endpoint the
element's manifest lists under `gpio_endpoints`. A model of the simulation (a register block
that raises a pulse once a second, for example) drives that endpoint with
`Bus::gpioWrite`, and the link carries the level to the other element. Name the endpoint, not
an instance, in the system manifest:

```yaml
links:
  - {name: pps, kind: gpio, a: cdh.ppsOut, b: payload.PpsCapture.pulseIn}   # ppsOut is under gpio_endpoints of cdh's manifest
```

An endpoint has either a device model or a link, not both.

#### Datagram links

`kind: datagram` puts a connectionless transport under the same endpoints: a
`Wsts::LinkDatagram` model is attached instead, and there is no listen/connect handshake
and no connection state. Each end binds a Unix datagram socket of its own,
`<WSTS_LINK_DIR>/<link>.a.sock` at end `a` (the `a:` instance) and `<link>.b.sock` at end
`b`, and sends to the other's with `sendto()`; `fprime-wsts run` sets `WSTS_LINK_DIR` for
every element, as for stream links. Both files are created at start-up: nothing waits for
the peer and nothing reconnects.

- **One message is one datagram.** The length, the sending element's simulated time and
  the bytes travel in a single `sendto()`; the receiver reads it whole, so there is no
  `readFully` resynchronisation.
- **A send with no peer's socket goes nowhere and is not retried.** In real time it counts
  in the link's dropped messages, as on a cable with nothing at the far end.
- **In lockstep it is held instead.** A send made before the peer has bound its socket
  waits in the outbox and is flushed as soon as the socket appears, and what arrives waits
  for the receiving element's next tick — exactly as for a stream link, so two lockstep
  runs record the same bytes.
- **It is never "up".** A datagram link counts in `links` and contributes
  `link.<name>.sent` / `.received`, but `links_up` only counts links with a connection:
  the system runner and `WstsSystem.links_up()` therefore wait for stream links only.

Both ends may send, as with a stream link; `a`/`b` only decide which path is `.a.sock` and
which is `.b.sock`. Faults and recording apply as on any byte stream endpoint.

#### Bus links (multi-drop)

`kind: bus` is a shared line with one master and several boards, as on RS-485: a flight
computer framing packets with a board address, and small boards, each with its own flight
software, that answer only their own address. `a` is the master's end, `b` the list of board
ends, each in an element of its own:

```yaml
links:
  - name: pwrbus
    kind: bus
    a: host.busUart                      # the master
    b: [nodeA.uart, nodeB.uart, nodeC.uart]
    wait: all                            # or any: when `run` and links_up() take the bus to be up
```

- **Every board hears the master; the master hears every board.** What flight software sends
  on the master's endpoint is delivered on every board's endpoint, whole; each board filters
  by address itself, as its flight code does. What a board sends reaches the master only:
  boards do not hear one another.
- **It is a stream link per board.** The bus is made of point-to-point links named
  `<bus>.<board element>` (`pwrbus.nodeB`), each over its own socket
  `<WSTS_LINK_DIR>/pwrbus.nodeB.sock`. A board's end is an ordinary `Wsts::LinkByteStream`
  (role `connect`): it cannot tell that it is on a bus. The master's end is a
  `Wsts::LinkBus`, the one device on its endpoint, which sends on every branch and delivers
  what any branch receives. `wsts-system.json` lists each branch under `links` (with
  `"kind": "bus"` and `"bus": "pwrbus"`) and the bus under `buses`, so the conductor,
  `status` (`link.pwrbus.nodeB.sent`), the simulation's telemetry (`pwrbus_nodeB_Sent`),
  scenarios and faults take each board as a link.
- **A board that is absent, stopped or slow is silent.** Its branch drops what the master
  sends in real time (counted in its dropped messages), as at a drop with no board on it, and
  the master's flight software sees its own timeout handling. In lockstep the branch holds what
  is sent for the board, as any link does.
- **`wait`.** With `all` (the default) `fprime-wsts run` and `WstsSystem.links_up()` wait
  for every board; with `any`, for the master and one board, so that a system can start with
  boards missing.
- **Faults.** `fault_set("pwrbus.nodeB", "drop")` acts at board B's own end and silences that
  board alone (directions `host_to_board`, `board_to_host`, `both`). `fault_set("pwrbus", …)`
  acts at the master's end, on every board (`host_to_boards`, `boards_to_host`, `both`).
- **A missing end.** A board whose instance is not in its topology is left off the bus (the
  master keeps the others); a master whose instance is missing leaves the bus out. Both are
  listed under `skipped_links`, and `--strict` makes them errors.

With a baud rate the bus is one line that its ends share, and they can collide on it:
[Link timing](#link-timing). Without one, two boards that answer at once are both delivered,
whole, in the order their messages arrive.

Not modelled: the drive-enable or direction pin of a half-duplex transceiver, and electrical
effects. Each board is its own element and process; boards built from one
flight deployment are still generated and built once per element, and can tell themselves
apart by an environment variable (`fprime-wsts run --env nodeB.MULTIDROP=3`) or a `main.start`
or `setup` snippet of their manifests.

#### Link timing

By default what is sent on a link has arrived at once. Give the link the timing of the line it
stands for, and time-outs, throughput margins and bus contention behave as they would on it:

```yaml
links:
  - name: hub
    a: cdh.hubDriver
    b: payload.hubDriver
    baud: 115200                         # bits a second, each way
    latency_ms: 2.5                      # from a bit leaving one end to its arrival at the other
  - name: pwrbus
    kind: bus
    a: host.busUart
    b: [nodeA.uart, nodeB.uart]
    baud: 9600
    duplex: half                         # the default: one pair for everyone
```

| Key | Meaning |
|---|---|
| `baud` | Bits a second on the line. A message takes its bytes times `bits_per_byte`; one sent while the line is busy waits for those this end sent before it. Each direction of a link has a line of its own |
| `bits_per_byte` | Bits on the line per byte: 10 (the default) for a UART with 8 data bits, no parity and 1 stop bit. For a rate given in payload bits (Ethernet, a SpaceWire data rate) use 8 |
| `latency_ms` | Milliseconds of propagation, switching or modem delay. May be given without a `baud`. The only one a `gpio` link takes |
| `tx_buffer` | Bytes that may wait for the line at each end (default 65536). A message that does not fit behind what waits is lost whole, and counted. One sent on an idle line always goes. Flight software is not told, and is never held up |
| `duplex` | A bus: `half` (the default), one pair that every end sends on, or `full`, where the master sends on a pair of its own and only the boards share one |
| `collisions` | A bus with a `baud`: `false` leaves collisions out (default `true`) |

**When a message is delivered.** Whole, when its last byte has arrived. In real time that is
measured on the host's clock (at `set_rate(10)`, ten times faster). In lockstep it is simulated
time, the same in every run, and the message is delivered at the receiver's first tick after
its arrival. So lockstep adds up to one of the receiver's tick periods to each hop: a link faster
than the ticks looks no faster than they are.

**Collisions.** A message that is on a bus's line while another end is sending is still
delivered, with the bytes that overlapped garbled, for everyone who hears it. Flight software
sees what it would on the wire: a bad check byte or a frame it cannot find. In lockstep the same
bytes are garbled into the same values in every run. What an end sends in a tick is on the line
from the tick's time on (or from the cycle or the end of the delay within the tick it is sent
in), so boards that keep out of each other's way by counting microseconds in a loop, not by
waiting, look as if they sent at once. Use `collisions: false` for them.

**Changing it during a run.** `system.set_link_timing("hub", baud=9600, latency_ms=20)` sets it at
every end, from the next message on: a throughput margin can be found by lowering `baud` until
flight software complains, without building again. (`baud=0` takes the time on the line away.)
Each end is the model `link.<name>` of its element (`link.pwrbus` at a bus's master,
`link.pwrbus.nodeB` at a board), so `model_set` in a scenario, from `fprime-wsts ctl` or from the
GDS (`wstsControl.MODEL_SET`) does the same for one direction. The link must have a timing in the
system manifest to start from.

**Seeing it.** `fprime-wsts status`, `link_traffic` in `status()`, and the channels
`<link>_Load` (percent of the time the line carried what this element sent), `_Queue`
(milliseconds until all it has sent is on its way), `_Lost` and `_Collisions`
([reference](reference.md#simulation-telemetry)). They are of what one element sends: the load of
a half-duplex bus is the sum over its ends, and the master's is the same on each of its branches.

#### Merging messages

A link delivers each send as a read of its own. A TCP connection does not: what was sent in quick
succession may come in one read, and a read may end inside a message. Flight software that takes a
read for a message works on the link and loses data in flight. F´'s `Svc.GenericHub` is an example: on
`Drv.TcpClient` and `Drv.TcpServer` with only a `Drv.ByteStreamBufferAdapter` between, it discards
a read that holds two messages, without a warning. To find out, have the link merge messages:

```yaml
links:
  - name: hub
    a: cdh.hubDriver
    b: payload.hubDriver
    merge_messages: true
```

What has arrived by the time it is delivered is then one run of bytes, handed on in reads of at most
the surrogate's `chunk` (1024 bytes by default). No byte is lost or reordered, so flight software with
framing between the hub and the driver does not notice ([below](#framing-a-hub)).

- **In lockstep** everything that arrives between two of the receiver's ticks is merged, the same in every
  run. That is more than TCP usually merges, and nothing it may not do.
- **In real time** what is there when the link looks is merged, so how much depends on the host. With
  the example's messages nearly every one shared a read, where the flight TCP drivers on one machine merged about three
  in four. So a run shows whether flight software copes, not what share of its data it would lose.
- **Faults and recordings** at the receiving end see the merged reads: a `drop` with `count=1` there loses a whole
  read. The counts of messages sent and received stay those of the sends.

`merge_messages: false` is the default behaviour, and lets a run change it:
`system.set_link_merging("hub")` turns merging on in both directions, `set_link_merging("hub", False)` off
(`model_set` of `merge_messages` on the model `link.<name>` does the same for what one element receives).
Without the key it cannot be changed during a run. It is for links of kind `bytestream`: a datagram
keeps its boundaries, and on a bus it is not modelled.

Links join byte streams (point to point, or a bus), GPIO discretes and datagrams. A register block is not linked
between elements: a register interface component is replaced inside its own element, and the
model behind it lives there (in-process, or attached through that element's bridge). Two
computers that share a dual-port memory or an FPGA need one external model attached to both
elements' bridges.

The surrogate accepts the set-up calls topology code makes on the socket drivers
(`configure`, `configureSend`, `configureRecv`, `start`, `stop`, `join`), so that code
compiles unchanged. It reports ready when `start` (or a UART's `open`) is called. In place of a socket
driver it does so again two ticks after a send that failed (an `error` fault), as the driver does once it
has connected again.

#### Framing a hub

The example's hubs (`examples/mission`, `connections Hub` of both topologies) stand on F´'s own
communications components, and are a pattern to copy for a hub over TCP or a UART:

```text
hub -> ComQueue -> FprimeFramer -> ComStub -> driver
hub <- PassThroughRouter <- FprimeDeframer <- FrameAccumulator <- ComStub <- driver
```

Each message travels in a frame with a start word, its length and a CRC, 12 bytes in all. The accumulator
finds the frames whatever reads they came in, and a damaged one is dropped alone. No component of the
project's own is needed for that: `ComQueue` and `PassThroughRouter` also turn the hub's buffer ports into the ports
of the framing components. What to get right:

- **`ComQueue`'s depth holds the largest burst.** It sends one message at a time and drops what does not
  fit, with a `QueueOverflow` event. Payload has about 150 channels, the simulation's
  own included, and most are sent in one burst each second, with the events of that moment. So its queue is 220 deep.
- **The messages that wait have a limit.** A waiting message holds a buffer, and `GenericHub` asserts when it
  gets none. When the peer goes away, or hangs with its connection open, a send blocks for a second at a time and
  messages pile up in front of `ComQueue`'s task, where its depth does not count. No number of buffers is enough
  for a peer that hangs: with 500 Payload stopped seconds after the socket was full. The example's
  `Components.HubGuard`, between the hub and `ComQueue`, lets 240 messages wait on Payload and drops the rest.
- **There are more buffers than the limit**, for the framing and for the other users of the pool (270 on Payload),
  and the queue of `ComQueue`'s task has room for more messages than the limit (250). The status of
  each send comes back through that queue, and `ComQueue` asserts when it is full.
- **A send that times out loses a message, not the link.** After ten time-outs `ComStub` waits for the driver's
  `ready`, which comes with a new connection only. When a peer that hung goes on, the old connection is still open, and
  the hub would stay silent. `HubGuard` also stands between `ComStub` and the driver, and reports a send that timed
  out as done. It counts what was lost in a `MessagesLost` event once there is room again.
- **`ComQueue` waits while the link is down.** It sends again when the driver reports `ready`, which socket
  drivers do each time they connect. A UART driver does so once, when it is opened: after a failed send
  the hub stays silent.

Framing keeps messages whole. It does not send lost ones again, and it does not hold back a sender.

#### Bursts of commands

`Svc.CommandDispatcher` takes commands and their responses on one queue. A command that finds it full is
dropped with an event, but a response that does stops the computer with an assert. A burst longer than the queue does
that on any computer, with a hub or without: the example's Cdh, with the framework's usual queue of 10, stopped at 11
commands. `Svc.GenericHub` asserts too, when a burst for the other computer leaves it no buffer. And
commands kept during an outage arrive as a burst when the other computer is back.

The example's `Components.CommandGate` stands in front of each dispatcher, and in front of Cdh's hub. It lets
20 commands wait for their responses and refuses more, with a `CommandRefused` event and a `BUSY` response.
What to get right:

- **The dispatcher's queue has room for more than the limit** (30 here). A command in progress takes one place in it at
  most, and the dispatcher's `run` and `pingIn` calls need some too.
- **The limit is below the dispatcher's own** (`CMD_DISPATCHER_SEQUENCER_TABLE_SIZE`, 25 in the example).
- **Responses can be lost** with the link. After 10 seconds without one the gate no longer waits for them
  (`ResponsesMissing`, reported with the next command), or an outage would end commanding for good.

A longer sequence has to be sent at the pace of its responses.

The events of a burst can stop the computer too. In F´'s `ComCcsds` subtopology, `ComQueue` takes the packets for the
ground and the status of each send on one task queue, 50 deep by default. A packet that finds it full is dropped, but the
status asserts. That takes a busy processor and some timing, so it shows only now and then: 100 commands at once
stopped the example's Cdh in one CI run. Its queue has room for 350 messages now (`ComCcsdsConfig.QueueSizes.comQueue`, overridden in
`examples/mission/config/project`), enough for the three events of each of 100 commands. To see whether your own
deployment has the problem, slow the two tasks (`slow` on `task:ComCcsds.comQueue` and on
`task:ComCcsds.aggregator`, a few milliseconds a message) and send a burst.

### ID windows

`ids` is the range of IDs that the flight software routes to an element, for example the
opcode ranges either side of a command splitter. It matters for the WSTS instances that
are added to each element:

- each element's `wstsControl` is placed inside its window (above the element's flight
  IDs, or at the top of the window), so its commands are routed to it like any others;
- windows must not overlap, so the `wstsControl` instances stay distinct in the merged
  dictionary, where an ID identifies an item.

Without `ids`, each `wstsControl` sits just above its own element's flight IDs, which is
right whenever the elements' flight IDs already follow the routing. Two elements whose
`wstsControl` instances would share IDs are an error, unless one of them is left out of the
merged dictionary ([`gds: false`](#elements-the-gds-does-not-decode)). `control.base_id` in an element's
manifest overrides the placement; `control: none` leaves the instance out.

## Running a system

Build each element once (they are separate F´ builds), then run the system directory:

```bash
fprime-wsts build examples/mission-sim/wsts/Mission
```

```bash
fprime-wsts run examples/mission-sim/wsts/Mission --gds --duration 30 --json
```

`run` starts every element with its own bridge and log directory
(`wsts-logs/<element>/sim.log`), waits until every link is connected, and exits non-zero
if any element exits on its own. With `--gds` it merges the elements' dictionaries with
`fprime-merge-dictionary` (the ground element's first), writes the result to
`wsts-logs/<System>Dictionary.json`, and starts one GDS against the ground element with
it. Events, telemetry and commands of every element are then available under their usual
names (`Payload.instrument.TAKE_SAMPLE`, `Cdh.wstsControl.SIM_PAUSE`,
`Payload.wstsControl.FAULT_SET`, ...).

A name that two elements both use, as two that instantiate the same subtopology do, is prefixed with
each one's deployment: `Cdh.CdhCore.cmdDisp.CMD_NO_OP` and `Payload.CdhCore.cmdDisp.CMD_NO_OP`. Their
IDs must differ: the merge stops at an ID that two different items use. The merge tool of F´ v4.3 cannot do this:
the toolkit runs that of v4.4, which it includes, in its place.

The merge needs every dictionary to come from the same project and framework versions
(`projectVersion` and `frameworkVersion` in their metadata); `build` warns and `run --gds`
stops when they differ. The project version is that of the simulation project the elements are
generated in, not of the flight software, so [elements at different flight software
versions](user-guide/systems.md#computers-on-different-flight-software-versions) merge. Elements on
[F´ v4.3 and v4.4](user-guide/systems.md#mixing-f-v43-and-v44) merge with `--permissive`: before the merge,
definitions that the two releases word differently but that decode the same (other annotations, an
enumeration with constants added) are made one.

A project that already merges its dictionaries with options of its own gives the same ones
under `merge`, so that the names in the GDS are the ones it uses elsewhere:

```yaml
merge: [--permissive, --prefer-primary, --namespace-all]
```

The options are those of `fprime-merge-dictionary`: `--permissive` (version differences are
warnings, here as well as in `build` and `run`), `--prefer-primary` (on a conflict of IDs
or definitions keep the ground element's entry), `--namespace-all` (every name is prefixed
with its deployment's: `Payload.Payload.instrument.TAKE_SAMPLE`) and `--no-namespace`.
Items the GDS decodes under a dropped ID are decoded as the ground element's.

### Elements the GDS does not decode

An element whose events, telemetry and commands never reach the ground under their own IDs
does not need its dictionary in the GDS: for example a computer that talks to another over
a link, where the other one turns what it receives into items of its own dictionary. Leave
it out of the merge with `gds: false`:

```yaml
elements:
  cdh: cdh.yaml
  sensor:
    manifest: sensor.yaml
    gds: false
```

Such an element is still built, run, linked, recorded and driven through its bridge
(`fprime-wsts status`, `ctl --element sensor`, `wsts_system["sensor"]` in pytest); only the
GDS does not know its items, and its `wstsControl` commands are therefore not in the GDS's
dictionary either; the ground element is given commands for it instead ([below](#commanding-an-element-the-gds-does-not-reach)). Its dictionary is not compared with the others, so it may be built on
another F´ framework version than the rest of the system. The other tools are still those
of one environment: `generate` warns when the FPP tools on PATH differ from what an
element's framework pins, and `build` uses the `fprime-util` on PATH for every element, but
those given a virtual environment of their own with `--tools <element>=<venv>`. The ground element cannot
have `gds: false`.

### Commanding an element the GDS does not reach

The ground element gets a component for each element with `gds: false`,
`WstsAdapted.<Element>Element` (instance `wsts<Element>`: `wstsNodeA` for `nodeA`). Its commands
are that element's actions, sent to its bridge, not over any flight link:

| Command | Action on the element |
|---|---|
| `MODEL_SET(model, key, value)` | `model_set`. `model` is an enumeration of the element's models (`WstsAdapted.<Deployment>Models`), so the GDS offers them as a list. Only where the element has models |
| `FAULT_SET`, `FAULT_CLEAR`, `FAULT_CLEAR_ALL` | `fault_set`, `fault_clear` on one of its endpoints (its end of a link included), or every fault |
| `INJECT_BYTES`, `INJECT_TEXT`, `INJECT_PACKET` | `inject_bytes`, `inject_packet`: bytes to its flight software as if from the device |
| `GPIO_FORCE`, `I2C_REG_SET`, `REG_SET`, `IRQ_RAISE` | The same actions on its endpoints |

The endpoint is an enumeration of the element's endpoints of the kind the command acts on
(`WstsAdapted.<Deployment>ByteStreams`, `...GpioPins`, ...: [Endpoint
commands](reference.md#endpoint-commands)), so the GDS offers only those, and a command is there
only where the element has such an endpoint.
| `SIM_PAUSE`, `SIM_RESUME`, `SIM_REBOOT` | `pause`, `resume`, `reboot` of that element |
| `FILE_CORRUPT`, `FILE_TRUNCATE` | `file_corrupt`, `file_truncate`: damage to a file of its flight software |
| `POWER_SET` | `power_set` of that element, the supply from a list; where it has [supplies](user-guide/power.md) |

```text
Host.wstsNodeB.FAULT_SET  busUart DROP BOTH 0 0 0
Cdh.wstsSensor.MODEL_SET  imu bias 0.2
```

A command completes when the other element has answered. The ground element posts `Applied`,
or `Failed` with the element's own reason (`nodeA: INJECT_BYTES failed: 'data' is not valid
hex`), and the command answers `EXECUTION_ERROR`. On the other element the
action is like one from any client of its bridge: applied between two ticks, recorded and
journaled there, so replays and snapshots stay exact. Nothing is added to what flight software
sends or receives. The ground element finds the bridges in `WSTS_ELEMENT_BRIDGES`, which
`fprime-wsts run` sets (`--auto-ports` included); an element run without a bridge has none, and
its commands fail with that reason.

Each component also has the element's simulation as telemetry, read from its bridge and published
with the ground element's `wstsControl` telemetry once a second:

| Channel | Value |
|---|---|
| `Reachable` | The element's bridge answered |
| `Tick`, `SimSeconds`, `Paused` | Where the element's simulation is |
| `ActiveFaults`, `LinksUp` | Faults armed on it; its links that are connected |
| `<endpoint>_BytesOut`, `_BytesIn`, `_Errors`, `_Unanswered` | Each of its bus endpoints' traffic, as its `bus_stats` counts it |

These are the simulation's view, not something the element's flight software sent: what it sends
over its links is flight data, unchanged. They are written in real time only. In stepped time
what another process has done by the time it is asked depends on the host, and the ground
element's telemetry must be the same in two runs.

The components are in `wstsControl`'s ID block (base ID + 0x100, + 0x200, …), which has room for
seven. Where the ground element's command dispatcher has no room for them, `generate` leaves them
out with a warning saying which constant to raise; the elements' bridges still take every action
(`fprime-wsts ctl --element`, `wsts_system["nodeA"]` in pytest, the MCP tools' `element`).
`examples/multidrop-sim` is the example: its boards have no ground link, and
`tests/e2e-multidrop/test_board_commands.py` commands them from the GDS.

Add `--gds-gui` to serve that GDS's browser GUI on the ground element and print its URL
(`--gds-gui-port`, default 5000; `--gds-gui-addr`, default `127.0.0.1`).

Scenarios and recordings are per element, since each element has its own ticks:

```bash
fprime-wsts run examples/mission-sim/wsts/Mission --scenario payload=overtemp.jsonl --record run1.jsonl
```

`--scenario <element>=<file>` plays a scenario on one element from start-up (once per
element; `--scenario-mode` is for all of them). `--record <element>=<file>` records one
element; a plain `--record run1.jsonl` records every element, to `run1.cdh.jsonl` and
`run1.payload.jsonl`. `--bridge` and `--files-dir` apply to a single deployment and are
rejected for a system.

For one file holding every element's recording there is `--record-merged <file>`:

```bash
fprime-wsts run examples/mission-sim/wsts/Mission --duration 30 --record-merged run.jsonl
fprime-wsts run examples/mission-sim/wsts/Mission --scenario-merged run.jsonl --scenario-mode responses
```

Each element records to a temp file under the log directory while the run is up; when it
stops they are merged into the one file, every line gaining `"element": <name>`. The lines
are per element in the order of the system's elements, each element's in the order it
recorded them: the file is not re-sorted by tick, because ticks are relative to each
element's own recording start and are not comparable across elements. The temp files are
removed once the merge has succeeded; a merge that fails names the element it could not read
and leaves them in the log directory. `--scenario-merged <file>` is the inverse: it splits
the file by `element` into one file per element and plays each on its element from start-up,
in the mode `--scenario-mode` gives (both `stimulus` and `responses` work, as they do for one
element). A merged file and the per-element `--record`/`--scenario` cannot be given together.
A merged recording replays with each element's ticks relative to its own replay start, so
cross-element timing shifts by the difference in when each element's recording started; that
is the price of one file, not a bug.

An element can still be run by itself with `fprime-wsts run <system>/<element>`: its links
then stay down, as with the other computer switched off.

### In lockstep

```bash
fprime-wsts run examples/mission-sim/wsts/Mission --stepped --duration 600 --record run.jsonl
```

runs the system in [lockstep](stepped-time.md#phase-4-what-is-built) (experimental): every
element in stepped time, stepped together on one time base by a conductor in `run`. Cdh's
ticks at 10 Hz and Payload's at 20 Hz are taken in the order of their simulated times, each
when the ones before it have finished, as fast as the host computes. What the hub carries
is delivered at the receiving element's first tick after the time it was sent at; what an
action makes flight software send counts as sent at the tick the action is recorded in. Two runs
record the same, byte for byte, on every element. `--duration` counts simulated seconds;
without it the system runs until interrupted, and a pause of any element (from the GDS,
`Cdh.wstsControl.SIM_PAUSE`, or a client) holds the whole system at the end of an instant,
until it is resumed. A plain `--scenario <file>` is then a
[system scenario](reference.md#system-scenarios): actions at simulated times, each for an
element or a link. A manifest of an element with `time: {mode: stepped}` runs its system in
lockstep by default; `--realtime` overrides it.

## Controlling a system

```python
from fprime_wsts.bridge import WstsSystem

with WstsSystem("examples/mission-sim/wsts/Mission") as system:
    system["payload"].inject_text("sensorUart", "$TEMP,48.0\n")  # one element's WstsBridge
    system.fault_set("hub", "drop", direction="a_to_b")          # a link, by name
    system.fault_set("payload.hubDriver", "corrupt", arg=0xFF)   # or <element>.<endpoint>
    system.fault_clear("hub")
    system.pause(); system.resume(); system.set_rate(2.0)        # every element
    print(system.links_up(), system.status())

    system.set_stepped(True)                    # lockstep, from here
    system.step(seconds=2.0)                    # both elements, to the same simulated time
    system.run_scenario("system.jsonl")         # actions on that time base
    system.set_stepped(False); system.resume()  # and back to real time
```

In lockstep `step` returns when every tick it took is finished on every element. A running
system switched to lockstep first brings the element that is behind (its clock started
later) to the other's time.

A link is faulted at its `a` end: `a_to_b` is what that element sends, `b_to_a` what it
receives, `both` cuts the link. A bus is faulted at its master (`host_to_boards`,
`boards_to_host`), and one board of it, `<bus>.<board>`, at that board's end
(`host_to_board`, `board_to_host`), which cuts off that board alone.

For tests, `-p fprime_wsts.pytest_plugin --wsts-system <dir> --wsts-gds` starts the system
for the session; the `wsts_system` fixture is a `WstsSystem`, and fprime-gds's
`fprime_test_api` works against the merged dictionary. See
[`tests/e2e/`](../tests/e2e), whose fixtures `cdh` and `payload` are the elements' bridges.

## Things to know

- **Time is per element, unless in lockstep.** Each element has its own tick source and
  tick count (in the example `Cdh` ticks at 10 Hz and `Payload` at 20 Hz). In real time
  `pause`, `resume` and `set_rate` on the system reach the elements one after another, not
  at the same instant, and runs are not repeatable across elements to tick granularity. In
  lockstep the system has one time base and is repeatable end to end.
- **Pausing one element** stops its rate groups while the others keep running, so
  whatever it sends periodically (telemetry, heartbeats) stops arriving. That is a useful
  test of how the rest of the system reacts to a computer that has gone quiet. What it
  sends from other threads still arrives: in the example, Payload's events go straight to
  the hub, so a paused Payload still reports that it was paused.
- **Message boundaries are kept** unless the link [merges messages](#merging-messages). Each send
  by flight software is delivered whole to the
  other side (in pieces of at most the surrogate's `chunk`, 1024 bytes by default). A real
  UART or TCP stream gives no such guarantee, so missing framing does not show up. This is so
  with a baud rate too: a message is late, not in pieces.
- **No link timing unless you give it.** Without `baud` or `latency_ms`
  ([Link timing](#link-timing)) bytes arrive as fast as the host delivers them. Bytes sent while the peer is not connected are lost (in lockstep they wait
  for it). In lockstep what a link brings arrives at the receiver's next tick, a latency of
  up to one of its tick periods that the wire does not have.
