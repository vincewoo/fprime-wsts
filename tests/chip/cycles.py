"""How long the main loop of the real SAMD21 program takes, tick by tick, in cycles of its processor: what
tests/e2e-samd/test_processor.py compares a simulation's times with. See README.md for how to make the program.

    pip install unicorn capstone
    python cycles.py CuriosityReference.elf TopTopologyDictionary.json > cycles.json

The program runs in the emulator of emulate.py: 85 ticks, then each command with the 16 ticks after it. The emulator
does not time anything: here every instruction takes what ARM's manual of the Cortex-M0+ says, and one cycle more
for each 8 bytes of flash that are not in the flash controller's cache (64 bytes, one wait state). Peripherals answer
at once. Interrupt handlers are left out: 57 cycles a tick.
"""
import json
import sys
from collections import OrderedDict
from pathlib import Path

from capstone import CS_ARCH_ARM, CS_MODE_MCLASS, CS_MODE_THUMB, Cs
from emulate import Chip, commands
from unicorn import UC_HOOK_BLOCK

IDLE, AFTER = 85, 17


def cycles_of(instruction):
    """(cycles, cycles more when it branches)"""
    name, operands = instruction.mnemonic, instruction.op_str
    registers = len(operands[operands.find("{") + 1:operands.find("}")].split(",")) if "{" in operands else 0
    if name == "pop":
        return (3 if "pc" in operands else 1) + registers, 0
    if name == "push" or name.startswith(("ldm", "stm")):
        return 1 + registers, 0
    if name in ("bl", "dsb", "dmb", "isb", "mrs", "msr"):
        return 3, 0
    if name.startswith(("ldr", "str")) or name in ("b", "b.w", "bx", "blx"):
        return 2, 0
    if name[0] == "b" and name[:3] not in ("bic", "bkp"):
        return 1, 1
    return 1, 0


class TimedChip(Chip):
    def __init__(self, path):
        self.cycles, self.blocks, self.cache, self.before = 0, {}, OrderedDict(), None
        self.decoder = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
        super().__init__(path)
        self.uc.hook_add(UC_HOOK_BLOCK, self._block)

    def _watch(self, *_):
        pass  # not the stack here

    def _block(self, uc, address, size, user):
        known = self.blocks.get((address, size))
        if known is None:
            costs = [cycles_of(i) for i in self.decoder.disasm(bytes(uc.mem_read(address, size)), address)]
            known = self.blocks[(address, size)] = (sum(c for c, _ in costs), costs[-1][1],
                                                    range(address >> 3, (address + size - 1 >> 3) + 1))
        cycles = known[0]
        if self.before is not None and address != self.before[0]:
            cycles += self.before[1]
        self.before = (address + size, known[1])
        for line in known[2]:
            if line in self.cache:
                self.cache.move_to_end(line)
                continue
            self.cache[line] = True
            cycles += 1
            if len(self.cache) > 8:
                self.cache.popitem(last=False)
        if not self.in_interrupt:
            self.cycles += cycles

    def ticks(self, count):
        found = []
        for _ in range(count):
            before = self.cycles
            self.tick(1)
            found.append(self.cycles - before)
        return found


def main():
    chip = TimedChip(Path(sys.argv[1]))
    chip.boot()
    result = {"idle": chip.ticks(IDLE)}
    for name, framed in commands(json.loads(Path(sys.argv[2]).read_text())):
        before = chip.cycles
        chip.receive(framed)
        received = chip.cycles - before
        result[name] = chip.ticks(AFTER)
        result[name][0] += received
    print("{\n" + ",\n".join(f"  {json.dumps(name)}: {json.dumps(ticks)}" for name, ticks in result.items()) + "\n}")


if __name__ == "__main__":
    main()
