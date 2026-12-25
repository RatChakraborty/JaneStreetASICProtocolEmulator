"""Runs inside the simulator (cocotb): one task's checker and a host around one design.

Checkers see the same interface as in the timed-I/O simulator, with time in clocks.
"""
import importlib
import json
import os
from pathlib import Path

import cocotb
from cocotb.triggers import First, Timer, ValueChange

from .. import hostlink as hl
from ..tio.sim import ProtocolError

NS = 16
FRAME_GAP = 16


class Pins:
    """The World interface for a real design. Chip pins are named ui3, uo1 or uio0."""

    def __init__(self, dut, mapping):
        self.dut, self.map, self.peer = dut, mapping, {}

    @property
    def now(self):
        return round(cocotb.simtime.get_sim_time("ns") / NS - self.zero)

    zero = 0

    def _bit(self, handle, i):
        v = handle.value[i]
        if str(v) not in "01":
            raise ProtocolError(f"unknown value on {handle._name}[{i}] at clock {self.now}")
        return int(v)

    def level(self, pin):
        kind, i = self.map[pin]
        if kind == "uo":
            return self._bit(self.dut.uo, i)
        if kind == "uio" and self._bit(self.dut.uio_oe, i):
            return self._bit(self.dut.uio_out, i)
        v = self.peer.get(pin)
        return 1 if v is None else v

    def drive(self, agent, pin, level):
        self.peer[pin] = level
        kind, i = self.map[pin]
        if kind == "ui":
            self.dut.ui[i].value = 1 if level is None else level
        elif kind == "uio":
            self.dut.peer[i].value = level or 0
            self.dut.peer_en[i].value = int(level is not None)

    async def play(self, agent):
        """Run a checker written as a generator."""
        d = self.dut
        for w in agent:
            if w[0] == "until":
                if w[1] > self.now:
                    await Timer((w[1] - self.now) * NS, "ns")
            else:
                while self.level(w[1]) != w[2]:
                    await First(ValueChange(d.uo), ValueChange(d.uio_out), ValueChange(d.uio_oe))
                    # Back to a time between clock edges.
                    late = round(cocotb.simtime.get_sim_time("ns")) % NS
                    if late:
                        await Timer(NS - late, "ns")


class Host:
    def __init__(self, dut):
        self.dut = dut

    async def frame(self, data, read=0):
        """Send bytes, then read 16-bit words."""
        d, out = self.dut, 0
        d.ui[1].value = 0
        await Timer(8 * NS, "ns")
        n = 8 * len(data)
        word = int.from_bytes(bytes(data), "big")
        for k in range(n + 16 * read):
            d.ui[2].value = word >> (n - 1 - k) & 1 if k < n else 0
            await Timer(8 * NS, "ns")
            if k >= n:
                b = str(d.uo.value[0])
                if b not in "01":
                    raise ProtocolError("unknown value on MISO")
                out = out << 1 | int(b)
            d.ui[0].value = 1
            await Timer(8 * NS, "ns")
            d.ui[0].value = 0
        await Timer(8 * NS, "ns")
        d.ui[1].value = 1
        await Timer(FRAME_GAP * NS, "ns")
        return [out >> 16 * (read - 1 - i) & 0xFFFF for i in range(read)]

    async def words(self, cmd, ch, words):
        await self.frame([cmd << 4 | ch, *(b for w in words for b in (w >> 8, w & 255))])

    async def status(self, ch):
        v = (await self.frame([hl.STATUS << 4 | ch], 1))[0]
        return v >> 15, v >> 8 & 15, v & 15

    async def stream(self, ch_in, ch_out, values, got):
        values = list(values)
        while True:
            _, _, free = await self.status(ch_in)
            if values and free:
                await self.words(hl.PUSH, ch_in, values[:free])
                values = values[free:]
            _, have, _ = await self.status(ch_out)
            if have:
                got += await self.frame([hl.POP << 4 | ch_out], have)
            elif not values:
                await Timer(300 * NS, "ns")


def clock():
    return round(cocotb.simtime.get_sim_time("ns") / NS)


async def attempt(dut, job, result):
    t = importlib.import_module(job['set'] if '.' in job['set'] else f"asicgen.bench.{job['set']}").TASKS[job["task"]]
    pins = Pins(dut, {p: (k, i) for p, (k, i) in job["pins"].items()})
    host, got = Host(dut), result["host"]
    await Timer(20 * NS, "ns")
    dut.rst_n.value = 1
    await Timer(20 * NS, "ns")
    for k in range(0, len(job["image"]), 64):
        await host.words(hl.WRITE, 0, [k, *job["image"][k:k + 64]])
    for pin, kind in t["pins"].items():
        if kind == "in":
            pins.drive("peer", pin, t.get("idle", {}).get(pin, 1))
    # Listening programs start first, so that none misses the beginning.
    for lane in reversed(job["lanes"]):
        await host.words(hl.START, lane["channel"], [lane["entry"]])
    pins.zero = result["zero"] = clock()
    checker = cocotb.start_soon(pins.play(t["check"](pins)))

    async def talk():
        await Timer(700 * NS, "ns")
        await host.stream(job.get("in", 0), job.get("out", 0), t["host_in"], got)
    cocotb.start_soon(talk())
    done = await First(checker, Timer(t["limit"] * NS, "ns"))
    if done is not None and not checker.done():
        raise ProtocolError("time limit: " + ("no activity seen" if not got else "unfinished"))
    checker.result()
    await Timer(6000 * NS, "ns")  # late or extra values
    result["clocks"] = pins.now
    if int(dut.clashes.value):
        raise ProtocolError("the chip and the other device drove a pin to different levels")
    if got != t["expect"]:
        raise ProtocolError(f"host received {got}")


@cocotb.test()
async def run(dut):
    job = json.loads(Path(os.environ["BENCH_JOB"]).read_text())
    result = dict(passed=False, reason="", host=[])
    dut.attached.value = 1
    try:
        await attempt(dut, job, result)
        result["passed"] = True
    except ProtocolError as e:
        result["reason"] = str(e)
        result["clocks"] = clock() - result.pop("zero", clock())
    Path(os.environ["BENCH_RESULT"]).write_text(json.dumps(result))
