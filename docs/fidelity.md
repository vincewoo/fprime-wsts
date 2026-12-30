# Fidelity

A simulated deployment is the flight software with specific things replaced. This page
says what those are. Each generated deployment also carries its own `wsts-report.md` with
the concrete list for that deployment. The [`wsts-fidelity` agent skill](user-guide/agents.md#wsts-fidelity)
turns that list into a review for a stated purpose: what answers on each bus endpoint,
the gaps that matter, and the step that closes each.

## What is the same as flight

- All component code above the substitution seam: managers, applications, command and data
  handling, communications framing, sequencing.
- The topology: instance names, base IDs, connections, rate-group membership and order.
- The hand-written topology set-up code, compiled unchanged.
- Command, event and telemetry identifiers of every flight component that is not replaced.
- The ground interface: the deployment's own communication stack talks to the GDS. A
  ground link that is not a socket has its driver replaced, and a
  [ground relay](reference.md#ground-relay) carries the driver's bytes to the GDS over TCP:
  the link's data rates and station passes are the relay's (`uplink_bps`, `downlink_bps`,
  `passes`), and its errors are faults on the endpoint (`bit_errors`, `burst_errors`, `drop`).
  Propagation delay, Doppler and the radio's own behaviour are not reproduced unless a model
  stands for the radio.

## What is different

| Area | In simulation | Consequence |
|---|---|---|
| Drivers | Replaced at their port interface | Driver internals (register sequences, device files, interrupt handling, DMA) are not exercised |
| Register blocks (a register interface component replaced) | The device driver is flight code; a model answers its register reads and writes and raises its interrupts | Register semantics are exactly what the model implements, no more. Bus timing, caches, the order of accesses from several cores, and access widths other than 4 and 8 bytes are not reproduced. A read that fails gives flight all ones |
| DMA | Not modelled by the toolkit. A model may read and write a buffer whose address a driver wrote into a register, once the project supplies the address translation (`Wsts::Dma`) | A DMA engine that moves data by itself needs a model of its own. Cache maintenance calls do nothing useful on a host |
| Device behaviour | Supplied by models | Only as good as the model. Timing inside a transaction is not modelled |
| Operating system | Linux/POSIX OSAL instead of the target's | Priorities are advisory; no priority inheritance or preemption guarantees; stack sizes are not enforced the same way |
| Memory of a chip | The workstation's. With [`memory`](user-guide/memory.md) in the manifest, what flight software takes of the chip's RAM is counted, with the stack frames of the program built for the chip | For the main loop of a deployment without an operating system. Replaced drivers count with their deepest case, calls through pointers inside them are not followed, and the heap is an estimate |
| Speed of a chip | A pass of the main loop takes no time. With [`cpu`](user-guide/processor.md) in the manifest, it takes what one number measured on the chip says, by the flight code that runs in it | For the main loop of a deployment without an operating system. Replaced drivers and interrupt handlers count as an average |
| Time | Host wall clock, optionally scaled | Not cycle-exact. A loaded host stretches ticks; the tick source does not burst to catch up |
| Stepped time (`--stepped`, experimental) | A tick is taken when flight software has finished the last one. Tasks run one at a time, in the order of their queues; time is simulated and stands still within a tick | A rate group that would overrun into the next cycle on the target does not: the overlap is removed, not reproduced, and a queue that overflows in flight because a consumer is slow may not overflow here. Priorities and preemption play no part. A rate group measures a cycle time of zero. Code that waits on the host, or on another task from inside a handler, cannot be stepped: the report's Time section lists what does ([below](#code-that-waits-on-the-host)) |
| Systems in lockstep (`run <system> --stepped`) | The elements are stepped together on one time base; what a link carries is delivered at the receiver's first tick after the time it was sent at. What an action (a plant's write, a scenario's action, ground uplink) makes flight software send between two ticks counts as sent at the next tick | A link has a latency of up to one of the receiver's tick periods, which the wire does not have; up to two for what an action makes flight software send at once. Within an instant the elements run at once, each in its own process, and see nothing of each other's work until the next |
| Plants ([dynamics simulators](user-guide/dynamics.md), stepped time only) | Stepped between instants: inputs read after an instant, held over the step, outputs written before the next | A command acts on the plant from the end of the instant it was given in, and its effect is seen from the next: one instant of latency, which a loop faster than the tick feels. A pulse shorter than a step is seen as a level, not as a pulse. The plant is only as good as its model, and computes the same bits only on the same build and machine |
| Time source (`Svc.PosixTime`, `Svc.ChronoTime`, `Svc.OsTime`) | Replaced by `Wsts.SimTime` | The host's clock in real time, as before; simulated time in stepped time |
| Setting the clock (`clock_settime`, `settimeofday`, `adjtime`, `adjtimex`, `tickSet`) | Moves flight software's own wall clock, never the host's ([Flight software's clock](user-guide/control.md#flight-softwares-clock)) | Only for code linked statically into the deployment; elsewhere the call fails with `EPERM`. An `adjtime` slew is a step. Absolute time-outs on timers (`timer_settime`, `timerfd_settime` with an absolute time) are not translated |
| Queue, task and raw time of the framework | The toolkit's (`Wsts_Os_Queue`, `Wsts_Os_Task`, `Wsts_Os_RawTime`): the framework's generic queue and the POSIX task and raw time, with a count and the stepped behaviour around them | In real time they behave as the ones they wrap. A task pinned to a core the host does not offer the process starts unpinned (one line on stderr says so) |
| Interrupts | Delivered on ordinary threads: a register block's on the thread that raises it (the tick thread for a model), one at a time | Code that relies on interrupt context (no blocking, masking) is not checked. Priorities, masking and nesting of the target's interrupts are not reproduced |
| Word size, byte order | Host's (64-bit little-endian on x86-64) | Code that depends on the target's representation behaves differently |
| Dictionary | Entries of replaced drivers are missing unless a mirror surrogate is used (channels the surrogate lacks are also dropped from the topology's telemetry packets); WSTS entries are added | Ground procedures that use a replaced driver's telemetry need a mirror surrogate |
| File system | Mapped into a sandbox of the run (`Os::File`, `Os::FileSystem`, `Os::Directory`; see "Files" in the reference) | What the target had as mounts is a directory tree made on demand; a path cannot name anything outside the sandbox. The raw I/O API of the VxWorks shim is the host's, as written. It never fails, fills up or loses data by itself: [storage faults](user-guide/storage.md) do that, in bytes and not in blocks |
| SpaceWire ([packet endpoints](user-guide/spacewire.md)) | The driver is replaced at its buffer interface; each packet is routed by its address bytes to the node at its logical address, and a node's reply reaches flight software during the send | The link's state, rate, time-codes and the time a packet takes are not modelled, nor routers beyond consuming path addresses. An error end of packet has no fault of its own. A client whose send path holds a lock its receive port takes would deadlock here, as it would not on the board, where replies come from the receive interrupt |
| Reboots ([Reboots](user-guide/reboots.md)) | A new process, with its files kept. After a power cycle its device models start afresh; after a reset (a watchdog, `reboot()`, a crash) they keep what they held, if they have `save()` | Files are damaged by the reset only with the faults `unsynced` and `cut_off` ([Storage faults](user-guide/storage.md)). In stepped time a hung task stops time, and no watchdog expires. Flight software starts up in no simulated time: `reboot.boot_ms` stands for all of it. What the computer's pins do while it starts is not modelled |
| Switched power ([Switched power](user-guide/power.md)) | A GPIO pin of flight software, a plant or a test switches a supply. Its devices stop answering and lose their registers; another computer on it goes down and boots | Power is there or not: no inrush, brown-out voltages, load on a supply, or current through the data lines of a device that is off (`unpowered: jams_bus` stands for one effect of it). A device settles in a fixed time |
| Links between computers ([systems](systems.md)) | Each send delivered whole and immediately to the other element | Framing errors, partial reads, line rate and latency are not reproduced unless injected as faults. Connection set-up and loss of a socket link are not modelled |
| Time across computers | In real time each element has its own tick, paced by the host clock | Elements are not synchronised to each other; pause and rate changes reach them one after another |

### An overloaded processor

Stepped time does not show one by itself: a tick waits until flight software has finished,
however slow it is. The only sign is `tick_times`, and that is measured in the host's time: a
target ten times slower than the host overruns long before it does.

To see what an overload does, slow a task on purpose with a
[`slow` fault](user-guide/control.md#slow-tasks). In stepped time the tasks then share one
simulated processor, the most urgent first, and queues fill, rate groups overrun and health
pings come late, the same in every run. With the Mission example, `Payload` gives way at the
same cost per message as it does in real time with its process held to one core.

What this does not give:

- **The target's margin.** What a message costs is a number you choose. The real one has to be
  measured on the target.
- **More than one core.** The simulated processor has one.
- **Work outside the tasks' queues.** The timer's own work, what a link's bytes cause before they
  reach a queue, and tasks of the VxWorks shim (`taskSpawn`) cost nothing and are not held up.
- **Time inside a handler.** A message's cost is spent before its handler runs; the handler itself
  still takes no simulated time and is not preempted.

## Choosing a seam

- Replace the **driver** (the default) when the device manager's logic is what you want to
  test. You write or reuse a device model.
- Replace the **device manager** when the device protocol is complex and not the subject of
  the test. You write one project surrogate; less flight code runs.
- Replace the **register interface component** when the device is an FPGA block or an SoC
  peripheral and its driver is what you want to test. You write a model of the block's
  registers; the driver, and everything above it, is flight code.
- A **mirror surrogate** costs the same as a driver surrogate plus keeping its model in
  step with the flight component, and gives a flight-identical dictionary.

## Repeatability

A scenario applies its actions at fixed ticks, and a recording replays at the ticks it was
recorded at. A merged recording (`--record-merged`) replays with each element's ticks
relative to its own replay start, so cross-element timing shifts by the difference in when
each element's recording started. In real time, the order in which flight threads run within
a tick is decided by the host scheduler: tests should assert on outcomes (an event occurred,
a channel reached a value) rather than on exact interleavings. In
[stepped time](user-guide/control.md#stepped-time-experimental) the order is fixed and two
runs record the same bytes, as long as nothing in the deployment waits on the host.

## Code that waits on the host

Stepped time sees what flight software does through the OSAL, and the C library's sleeps. Code that reads the
host's clock, starts a thread of its own, waits for another thread or blocks on a device
works around it. Each generated `wsts-report.md` has a **Time** section that lists such
code in the components the deployment builds, read from their sources, with what each
costs in stepped time:

| What the code does | In stepped time |
|---|---|
| Sleeps (`Os::Task::delay`, `usleep`, `nanosleep`, `std::this_thread::sleep_for`, …) | A task sleeps in simulated time, and is woken at its instant. On the thread of the tick itself (a passive component a passive rate group calls) it is a sleep of the host: the same result, more slowly |
| Reads the host's monotonic clock, or the host's state | Two runs differ. A task's monotonic clock runs ahead of the host's by the simulated time stepped, so a loop that sleeps until a time-out ends when it should |
| Waits on a device or socket | What arrives lands in whichever tick is being taken |
| Starts a thread outside `Os::Task` | Its work is not counted and does not wait for the turn: two runs differ |
| Waits for another thread from a handler | Found blocked after some 20 ms of host time, and the other tasks go on: the order is not fixed any more. If only a later tick brings what it waits for, the tick does not finish and is reported stuck, or left to a [watchdog](user-guide/reboots.md#a-task-that-hangs) |

The list is read from text, so it shows calls whether or not a run reaches them, and does
not see a wait reached through another module. `fprime-wsts survey` gives the same list
before a manifest is written.

Pausing the simulation stops the flight rate groups, which also stops downlink: the
response to `SIM_PAUSE` arrives after the resume. Uplink does not depend on the rate
groups, so `SIM_RESUME` gets through.
