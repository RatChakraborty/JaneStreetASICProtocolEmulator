"""Runs tools/protohost.py against the RTL. The tool is ordinary blocking code, so it runs in a thread."""
import os
import sys
from pathlib import Path

import cocotb
from cocotb.task import bridge, resume
from cocotb.triggers import Timer

from . import cosim

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import protohost  # noqa: E402


class Spi:
    """MicroPython's SPI and chip-select pin, moving bits in simulated time."""

    def __init__(self, dut):
        self.dut = dut

    @resume
    async def value(self, v):
        self.dut.ui[1].value = v
        await Timer(16 * cosim.NS, "ns")

    @resume
    async def write_readinto(self, data, back):
        d = self.dut
        for i, byte in enumerate(data):
            got = 0
            for k in range(8):
                d.ui[2].value = byte >> (7 - k) & 1
                await Timer(8 * cosim.NS, "ns")
                got = got << 1 | int(d.uo.value[0])
                d.ui[0].value = 1
                await Timer(8 * cosim.NS, "ns")
                d.ui[0].value = 0
            back[i] = got


@cocotb.test()
async def loopback(dut):
    """The program returns every value plus one, on the last lane."""
    sys.path.insert(0, os.environ["DESIGN"])
    import asm
    dut.attached.value = 1
    await Timer(20 * cosim.NS, "ns")
    dut.rst_n.value = 1
    await Timer(20 * cosim.NS, "ns")
    spi = Spi(dut)
    chip = protohost.Chip(spi, spi)
    generated = Path(os.environ["DESIGN"], "table.json").exists()
    lane = 0 if generated else 3
    text = ("lane\nl:\n(pull a) (push (add a 1))\njmp l\n" if generated else
            "host in 3\nhost out 3\nlane 3\nl: pull r1\nadd r1, r1, 1\npush r1\njmp l\n")
    free = int(os.environ.get("FREE", 4))

    def user():
        chip.load(asm.assemble(text))
        got = []
        for v in (0, 0x1234, 0xFFFF, 0x7FFF, 41):
            chip.send(v)
            got.append(chip.receive())
        running = chip.status(lane)
        chip.stop(lane)
        return got, running, chip.status(lane)
    got, running, stopped = await bridge(user)()
    assert got == [1, 0x1235, 0, 0x8000, 42], got
    assert running == (1, 0, free) and stopped == (0, 0, free), (running, stopped)
