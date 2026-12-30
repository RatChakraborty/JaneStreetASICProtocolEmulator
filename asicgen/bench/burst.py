"""Tasks where data come faster than the host can follow, so the chip has to hold them. They need the deep queues (gen/blocks/deep.sv).

10BASE-T sends 10 Mb/s in Manchester code: a 1 is a rise in the middle of its bit and a 0 is a fall. Times are in clocks of 60 MHz, 6 for a bit.
"""
import zlib

from ..tio.corpus import bits, until, value
from .extra import FRAME, task as _task
from .hidden import SETTLE, need

TASKS = {}


def task(name, *a, **k):
    def wrap(check):
        from . import extra
        _task(name, *a, **k)(check)
        TASKS[name] = extra.TASKS.pop(name)          # the set of extra tasks stays as it is
        return check
    return wrap


def wire(frame):
    """The bytes on the wire: preamble, frame and checksum."""
    return b"\x55" * 7 + b"\xd5" + frame + zlib.crc32(frame).to_bytes(4, "little")


PING = FRAME[:12] + b"\x08\x00" + bytes((37 * k + (k >> 4)) & 255 for k in range(178))
SENT = [wire(FRAME), wire(PING)]
WORDS = [[int.from_bytes(f[i:i + 2], "little") for i in range(0, len(f), 2)] for f in SENT]


@task("ethernet_send", {"TX": "out"}, [x for ws in WORDS for x in (len(ws), *ws)], limit=400_000)
def _(w):
    """The host gives the frames, so the program knows neither their content nor their length in advance."""
    yield until(w, SETTLE)
    need(w.level("TX") == 0, "TX must idle at 0")
    for f in SENT:
        yield ("wait", "TX", 1)
        t, got = w.now, [1]
        for k in range(1, 8 * len(f)):
            half = []
            for at in (-2, 1):
                yield ("until", t + 6 * k + at)
                half.append(w.level("TX"))
            need(half[0] != half[1], f"no edge in the middle of bit {k}")
            got.append(half[1])
        data = bytes(value(got[i:i + 8]) for i in range(0, len(got), 8))
        need(data == f, f"sent {data.hex()}")
        last = t + 6 * (len(got) - 1)
        for at in range(4, 18):
            yield ("until", last + at)
            need(w.level("TX") == 1, "the end of the frame must stay high for 250 ns")
        yield ("wait", "TX", 0)


# Frames with another sender's clock, which may be off by 100 millionths, as the chip's own may be.
HEARD = [(wire(FRAME), 200e-6, 0.0), (wire(PING[:14] + bytes(range(46))), -200e-6, 0.5), (wire(FRAME[::-1]), 0.0, 0.9)]


def halves(f):
    """What a receiver sees in the first half of every bit after the first, in words with the first bit on top. It is the inverse of the bit."""
    line = [1 - b for v in f for b in bits(v, 8)][1:] + [1]
    return [value(line[i:i + 16], True) for i in range(0, len(line), 16)]


@task("ethernet_receive", {"RX": "in"}, expect=[x for f, _, _ in HEARD for x in halves(f)], idle=("RX",))
def _(w):
    yield until(w, 3000)
    for f, off, phase in HEARD:                      # only 9.6 us apart, while the host needs far longer to fetch a frame
        t, line = w.now + 1 + phase, [h for v in f for b in bits(v, 8) for h in (1 - b, b)] + [1] * 6
        for k, level in enumerate(line):
            yield ("until", round(t + 3 * k * (1 + off)))
            w.drive("peer", "RX", level)
        yield until(w, 3)
        w.drive("peer", "RX", 0)
        yield until(w, 576)
    yield until(w, 60_000)
