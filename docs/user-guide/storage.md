# Storage faults

Flight software keeps parameters, logs, sequences and data products in files, and the storage under
them goes wrong: it fills up, a write fails, a bit flips, a reset comes in the middle of a save. In the
simulation those files are in a [sandbox on the host](../reference.md#files), where nothing ever goes
wrong unless you ask for it:

```python
wsts.fault_set("file:/ram0/*", "full", arg=1000)                      # 1000 more bytes fit
wsts.fault_set("file:/ram0/PrmDb.dat", "error", direction="to_device") # writing it fails
wsts.fault_set("file:/ram0/PrmDb.dat", "cut_off", arg=10)             # reset after 10 more bytes
wsts.file_corrupt("/ram0/PrmDb.dat", offset=-1)                       # damage what is stored
wsts.fault_clear("file:/ram0/*")
```

Nothing has to be set up in the manifest. The faults act on `Os::File`, `Os::FileSystem` and
`Os::Directory`, so on F´'s own components (`Svc.PrmDb`, `Svc.FileManager`, `Svc.ComLogger`, `Svc.DpWriter`,
...) and yours alike.

## Which files

The target of a fault is `file:` and a path as flight software names it, with `*` for any characters,
`/` included:

| Target | Files |
|---|---|
| `file:/ram0/PrmDb.dat` | That one |
| `file:/ram0/*` | Everything under `/ram0`: one of the target's storages |
| `file:*.log` | Every log |
| `file:*` | All of them |
| `file:/ram0/*:open` | Opening them, a target of its own (below) |

A path starts with `/` or `*`. A file that flight software names without a directory, `PrmDb.dat`, is
`file:/PrmDb.dat`, unless it changed its working directory. On a system the element comes first:
`payload.file:/ram0/*`. `fault_clear` takes the target as it was given to `fault_set`, or `*` for every fault.

As for any fault, `count` and `ticks` say how long it lasts. `to_device` is what flight software writes, and
`to_flight` what it reads.

## What can go wrong

| `kind` | Writing (`to_device`) | Reading (`to_flight`) | `arg` |
|---|---|---|---|
| `full` | What fits is written, and the write returns `NO_SPACE` | | Bytes that still fit |
| `error` | The write fails; so do a flush, preallocating, renaming and removing | The read fails | A status of `Os::File`, below; 0: `OTHER_ERROR` |
| `drop` | Reported as written, and lost: the file keeps what it had there | The file seems to end here | |
| `corrupt` | Stored with every byte XOR `arg` | Read so; what is stored stays good | Mask |
| `stuck` | As `drop` | Every byte read is `arg`, as from erased flash with 255 | Value |
| `bit_errors`, `burst_errors` | As on a byte stream, in what is stored | ... in what is read | Mean distance between errors, in bits or bytes |
| `delay` | Takes `arg` ms longer | Takes `arg` ms longer | ms |
| `cut_off` | The computer is reset when `arg` more bytes are written | | Bytes |
| `unsynced` | A reset loses what was written and not synced | | |

The statuses for `error`: 1 `DOESNT_EXIST`, 2 `NO_SPACE`, 3 `NO_PERMISSION`, 4 `BAD_SIZE`, 5 `NOT_OPENED`, 6
`FILE_EXISTS`, 7 `NOT_SUPPORTED`, 8 `INVALID_MODE`, 9 `INVALID_ARGUMENT`, 10 `NO_MORE_RESOURCES`, 11 `OTHER_ERROR`.

**Opening** is apart, so that a test can have the open go well and the write fail, or the other way round.
`file:<path>:open` takes `error` and `delay`. `to_device` is opening a file to write it, and creating a
directory; `to_flight` is opening either to read it.

### A full storage

`full` counts. Bytes a file grows by are taken from what fits, and overwriting takes none. Removing a file,
truncating it, or renaming another over it gives its bytes back. So a component that deletes its oldest log
to make room can be seen to recover. `Os::FileSystem::getFreeSpace` reports what fits.

With `full` armed at the start of a run, on all that is under a directory, you give that storage a size:

```json
{"tick": 0, "op": "fault_set", "endpoint": "file:/ram0/*", "kind": "full", "arg": 1048576}
```

### Damage to what is stored

`corrupt` damages data on its way. To damage a file that is there, as radiation or a worn block does:

| Action | Effect |
|---|---|
| `file_corrupt(path, offset=0, count=1, mask=0xFF)` | `count` bytes from `offset` are XORed with `mask`; a negative `offset` counts from the end |
| `file_truncate(path, size=0)` | The file ends after `size` bytes |

Flight software usually reads such a file at its next start, so follow it with a
[reboot](reboots.md): `wsts.file_corrupt("/ram0/PrmDb.dat", -1)`, then `wsts.reboot(reset=True)`.

## A reset in the middle of a write

A save is several writes in one handler, and a [reboot](reboots.md) falls between two ticks, so it never
falls inside a save. `cut_off` does: flight software writes `arg` more bytes to the files it names, and the
computer is reset there, in the middle of a write if that is where they end. The bytes up to there are
stored. It happens once, and the computer boots again after `reboot.boot_ms`, its devices still powered.

Which byte it is decides what flight software finds, so try them all:

```python
@pytest.mark.parametrize("at", range(1, 40))
def test_parameters_survive_a_reset_during_a_save(fprime_test_api, wsts, at):
    boot = wsts.status()["boot"]
    wsts.fault_set("file:/ram0/PrmDb.dat", "cut_off", arg=at)
    fprime_test_api.send_command("MyDeployment.prmDb.PRM_SAVE_FILE", [])
    fprime_test_api.assert_event("MyDeployment.wstsControl.SimBooted", timeout=10)
    ...
```

`Svc.PrmDb` of F´ v4.4 does not survive it. It writes over its file in place, and the checksum last: in the example, a save cut
off after any byte but the last leaves a file that fails its checksum when it is loaded, and the parameters that were
saved before are gone too.

### What was never synced

On the host, whatever flight software wrote is in the file at once. A real file system keeps it in memory
for a while, and a reset loses it unless flight software synced the file: `write` with `WAIT` (F´'s default),
a file opened with `OPEN_SYNC_WRITE`, or `flush()`. With `unsynced` armed, the simulation does the same: at the
next boot, however the computer went down, each file has what it had when it was last synced.

```python
wsts.fault_set("file:*", "unsynced")
```

It is the worst case. Data that is not synced is never stored by itself, however much time passes, while
creating, truncating, renaming and removing are stored at once. So a file that is written with `NO_WAIT` and renamed over a
good one is **empty** after a reset: sync it before renaming. `Svc.FileUplink` writes with `NO_WAIT`.

What was written before the fault was armed is safe, and clearing the fault makes everything safe. The log of
the boot names each file that lost data.

## Ask for one

| From | |
|---|---|
| A test | `fault_set`, `file_corrupt` and `file_truncate` of the bridge, as above |
| A scenario | `{"tick": 200, "op": "file_corrupt", "path": "/ram0/PrmDb.dat", "offset": -1}`; in a system scenario with `"element"` |
| The GDS | `<Deployment>.wstsControl.FAULT_SET` with the target as text, `FILE_CORRUPT`, `FILE_TRUNCATE` |
| The command line | `fprime-wsts ctl <dir> fault_set endpoint='file:/ram0/*' kind=full arg=1000` |

An F´ command takes 40 characters of text by default, so name a long path with a `*`:
`file:*PrmDb.dat`.

A fault that is armed stays so through a reboot, `full` with what still fits. Storage faults repeat in stepped time, as
all others do, and `FaultTriggered` says when one was first met. A [snapshot](snapshots.md#after-a-reboot) holds
them too, with the files as they are.

## Limits

- **Only files opened through F´'s `Os` layer.** Code that calls `open()`, `fopen()` or `std::ofstream` itself, or the
  raw I/O of the VxWorks shim (`ioLib`), is not in the sandbox and meets no faults.
- **A storage has bytes, not blocks.** Nothing is rounded up to a block, names and directories take no room, and a file can still be
  created when it is full. The total that `getFreeSpace` reports is the host's.
- **Losing unsynced data needs somebody to boot the computer again**: `fprime-wsts run`, or the pytest plugin.
- `wstsEndpoints.FAULT_SET`, and the commands for a computer that the GDS does not reach, take an endpoint from a
  list, and files are not in it. `FILE_CORRUPT` and `FILE_TRUNCATE` are there for such a computer; for the faults use
  the bridge or a scenario.
