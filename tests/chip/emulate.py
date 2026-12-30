"""How deep the stack of the real SAMD21 program gets, command by command: what tests/e2e-samd/test_memory.py
compares a simulation's numbers with. See README.md for how to make the program.

    pip install unicorn
    python emulate.py CuriosityReference.elf TopTopologyDictionary.json > depths.json

The program is not changed. It runs in the Unicorn emulator of the processor (a Cortex-M0+), with as much of the
chip around it as the program needs: the DMA controller moves the UART's bytes, and the other peripherals are
registers that keep what is written to them, and change when the program spins on one. Interrupts come while the
program sleeps (`wfi`), one for each tick and each finished DMA transfer.
"""
import binascii
import json
import os
import struct
import sys
from pathlib import Path

from unicorn import (UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_MCLASS, UC_MODE_THUMB, Uc)
from unicorn.arm_const import (UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R12, UC_ARM_REG_SP,
                               UC_CPU_ARM_CORTEX_M0)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))
from fprime_wsts.memory import Elf  # noqa: E402

DMAC, RTC = 0x41004800, 0x40001400
WFI = b"\x30\xbf"


class Chip:
    def __init__(self, path):
        self.elf = Elf(path)
        self.symbols = {s.name: s.value for s in self.elf.symbols}
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        self.uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M0)
        self.uc.mem_map(0, 0x40000)
        self.uc.mem_map(0x20000000, 0x10000)
        self._load()
        self.registers, self.spins = {}, {}
        self.channels = [{"A": 0, "B": 0, "flags": 0} for _ in range(12)]
        self.channel = self.pending = 0
        self.started = []
        self.received = [0, 0]  # which of the two receive buffers is filled, and how far
        self.sent = []
        self.base = next(v for k, v in self.symbols.items() if "dmac_base" in k)
        self.writeback = next(v for k, v in self.symbols.items() if "dmac_writeback" in k)
        for start, size in ((0x800000, 0x100000), (0x40000000, 0x6000000), (0x60000000, 0x1000), (0xE0000000, 0x100000)):
            self.uc.mmio_map(start, size, self._read, start, self._write, start)
        self.top = self.elf.word(0)
        self.phase, self.in_interrupt, self.lowest = "boot", False, {}
        self.uc.hook_add(UC_HOOK_CODE, self._watch)
        for symbol in self.elf.symbols:
            if "defaultSwAssert" in symbol.name and symbol.kind == 2:
                self.uc.hook_add(UC_HOOK_CODE, self._failed, None, symbol.value & ~1, symbol.value & ~1)
        main = next(s for s in self.elf.symbols if s.name == "main")
        code = self.elf.read(main.value & ~1, main.size)
        self.sleep = (main.value & ~1) + next(i for i in range(0, main.size, 2) if code[i:i + 2] == WFI)

    def _load(self):
        data = self.elf.data
        segments, = struct.unpack_from("<I", data, 28)
        size, count = struct.unpack_from("<HH", data, 42)
        for i in range(count):
            kind, offset, _, address, length = struct.unpack_from("<5I", data, segments + i * size)
            if kind == 1 and length:
                self.uc.mem_write(address, data[offset:offset + length])

    # ---- Peripherals ----

    def _read(self, uc, offset, size, base):
        at = base + offset
        if DMAC <= at < DMAC + 0x100:
            channel = self.channels[self.channel]
            known = {0x3F: self.channel, 0x40: channel["A"], 0x44: channel["B"], 0x4E: channel["flags"], 0x4F: 0,
                     0x20: self.pending, 0: self.registers.get(at, 0) & ~1}
            if at - DMAC in known:
                return known[at - DMAC]
        if RTC <= at < RTC + 0x400 and at & 0xFF in (8, 0xA, 0x10):
            return 0
        spin = (uc.reg_read(UC_ARM_REG_PC), at)
        self.spins[spin] = self.spins.get(spin, 0) + 1
        value = self.registers.get(at, 0)
        if self.spins[spin] % 64 > 40:  # it waits for a bit to change
            value ^= 0xFFFFFFFF
        return value & ((1 << 8 * size) - 1)

    def _write(self, uc, offset, size, value, base):
        at = base + offset
        if DMAC <= at < DMAC + 0x100:
            channel = self.channels[self.channel]
            where = at - DMAC
            if where == 0x3F:
                self.channel = value & 15
                return
            if where == 0x40:
                if value & 1:
                    channel.update(A=0, flags=0)
                else:
                    if value & 2 and not channel["A"] & 2:
                        first = bytes(uc.mem_read(self.base + 16 * self.channel, 16))
                        uc.mem_write(self.writeback + 16 * self.channel, first)
                        if self.channel != 1:  # the receiver's waits for bytes
                            self.started.append(self.channel)
                    channel["A"] = value
                return
            if where == 0x44:
                channel["B"] = value & ~(3 << 24)
                if value >> 24 & 3 == 1:
                    channel["flags"] |= 4
                return
            if where == 0x4E:
                channel["flags"] &= ~value
                return
        self.registers[at] = value
        self.spins.clear()

    def _descriptor(self, at):
        return struct.unpack("<HHIII", self.uc.mem_read(at, 16))

    # ---- The program ----

    def _watch(self, uc, address, size, user):
        name = "interrupts" if self.in_interrupt else self.phase
        depth = self.top - uc.reg_read(UC_ARM_REG_SP)
        if depth > self.lowest.get(name, 0):
            self.lowest[name] = depth

    def _failed(self, uc, address, size, user):
        print(f"an assert failed in {self.phase}, called from {uc.reg_read(UC_ARM_REG_LR):#x}", file=sys.stderr)
        sys.stderr.flush()
        os._exit(1)

    def run(self, start):
        """Up to where the main loop sleeps"""
        self.uc.emu_start(start | 1, self.sleep, timeout=60 * 10 ** 6)

    def interrupt(self, name):
        kept = [*range(UC_ARM_REG_R0, UC_ARM_REG_R12 + 1), UC_ARM_REG_LR, UC_ARM_REG_SP]
        values = [self.uc.reg_read(register) for register in kept]
        self.uc.reg_write(UC_ARM_REG_SP, values[-1] - 32)  # what the processor pushes
        self.uc.reg_write(UC_ARM_REG_LR, self.sleep | 1)
        self.in_interrupt = True
        self.run(self.symbols[name])
        self.in_interrupt = False
        for register, value in zip(kept, values):
            self.uc.reg_write(register, value)
        self.run(self.sleep + 2)

    def finish_transfers(self):
        while self.started:
            channel = self.started.pop(0)
            at, chain = self.base + 16 * channel, []
            while at and len(chain) < 20:
                chain.append(self._descriptor(at))
                at = chain[-1][4]
            if channel == 0:
                self.sent += [bytes(self.uc.mem_read(source - count, count)) for _, count, source, _, _ in chain]
            control, _, source, target, _ = chain[-1]
            self.uc.mem_write(self.writeback + 16 * channel, struct.pack("<HHIII", control & ~1, 0, source, target, 0))
            self.channels[channel]["A"] &= ~2
            self.channels[channel]["flags"] |= 2
            self.pending = channel
            self.interrupt("DMAC_Handler")

    def boot(self):
        self.uc.reg_write(UC_ARM_REG_SP, self.top)
        self.run(self.elf.word(4) & ~1)
        self.finish_transfers()

    def tick(self, count):
        for _ in range(count):
            self.interrupt("RTC_Handler")
            self.finish_transfers()

    def receive(self, data):
        """Bytes on the wire, into the two buffers that the receiver's DMA fills in turn"""
        while data:
            first = self._descriptor(self.base + 16)
            nodes = [first, self._descriptor(first[4])]
            control, count, source, target, following = nodes[self.received[0]]
            part = data[:count - self.received[1]]
            data = data[len(part):]
            self.uc.mem_write(target - count + self.received[1], part)
            self.received[1] += len(part)
            self.uc.mem_write(self.writeback + 16,
                              struct.pack("<HHIII", control, count - self.received[1], source, target, following))
            if self.received[1] == count:
                self.received = [self.received[0] ^ 1, 0]
                self.uc.mem_write(self.writeback + 16, struct.pack("<HHIII", *nodes[self.received[0]]))
                self.channels[1]["flags"] |= 2
                self.pending = 1
                self.interrupt("DMAC_Handler")
                self.finish_transfers()


def commands(dictionary):
    """Each command as a frame of the ground link, its arguments zeros and `true`. Not those that reset the
    processor, nor the transfer over SPI, which waits for a peripheral that is not modelled"""
    size = {t["qualifiedName"]: t["underlyingType"].get("size", 0) // 8
            for t in dictionary["typeDefinitions"] if t["kind"] == "alias"}
    for command in dictionary["commands"]:
        name = command["name"]
        if "RESET" in name.upper() or name.endswith("SPI") or "wsts" in name:
            continue
        arguments = b"".join(b"\xff" if p["type"]["name"] == "bool" else bytes(p["type"].get("size", 32) // 8)
                             for p in command["formalParams"])
        packet = bytes(size["FwPacketDescriptorType"]) + command["opcode"].to_bytes(size["FwOpcodeType"], "big") + arguments
        framed = struct.pack(">II", 0xDEADBEEF, len(packet)) + packet
        yield name, framed + struct.pack(">I", binascii.crc32(framed))


def main():
    chip = Chip(Path(sys.argv[1]))
    chip.boot()
    chip.phase = "ticks"
    chip.tick(85)
    for name, framed in commands(json.loads(Path(sys.argv[2]).read_text())):
        chip.phase = name
        chip.receive(framed)
        chip.tick(17)
    assert len(chip.sent) >= 17, "it has not answered every command"
    print(json.dumps(chip.lowest, indent=2))


if __name__ == "__main__":
    main()
