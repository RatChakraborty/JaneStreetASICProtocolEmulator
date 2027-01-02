"""Tasks added for the chips with deep queues: the chip as an SPI target in modes 1 to 3, and as a CAN node that checks and acknowledges frames.

The programs for them were written with these checkers at hand, like those for extra.py. Times are in clocks of 60 MHz.
"""
from ..tio.corpus import bits, until, value
from .extra import task as _task
from .hidden import need

TASKS = {}


def task(name, *a, **k):
    def wrap(check):
        from . import extra
        _task(name, *a, **k)(check)
        TASKS[name] = extra.TASKS.pop(name)          # the set of extra tasks stays as it is
        return check
    return wrap


# The chip as an SPI target, with a controller at 3 MHz. Mode 0 is among the visible tasks.
TO_CHIP, FROM_CHIP = [0xC5, 0x1A, 0x01, 0xFE], [0x3C, 0x81, 0xFE, 0x01]


def target(mode):
    cpol, cpha = mode >> 1, mode & 1

    def check(w):
        w.drive("peer", "CS", 1)
        w.drive("peer", "SCK", cpol)
        yield until(w, 6000)                         # the controller does not wait, so the host needs time to fill the queue
        for v, want in zip(TO_CHIP, FROM_CHIP):
            got, data = [], bits(v, 8, True)
            w.drive("peer", "CS", 0)
            if not cpha:
                w.drive("peer", "MOSI", data[0])
            yield until(w, 10)
            for k in range(8):
                w.drive("peer", "SCK", 1 - cpol)
                if cpha:
                    w.drive("peer", "MOSI", data[k])
                else:
                    got.append(w.level("MISO"))
                yield until(w, 10)
                w.drive("peer", "SCK", cpol)
                if cpha:
                    got.append(w.level("MISO"))
                elif k < 7:
                    w.drive("peer", "MOSI", data[k + 1])
                yield until(w, 10)
            w.drive("peer", "CS", 1)
            need(value(got, True) == want, f"MISO {value(got, True):#x}, wanted {want:#x}")
            yield until(w, 20)
    return check


for _m in (1, 2, 3):
    task(f"spi_target{_m}", {"CS": "in", "SCK": "in", "MOSI": "in", "MISO": "out"}, FROM_CHIP, TO_CHIP, idle=("SCK",) if _m == 1 else ())(target(_m))


# CAN at 1 Mb/s, 60 clocks per bit. The chip receives and has to acknowledge a frame only if its checksum is right.
def crc15(data):
    c = 0
    for b in data:
        c = (c << 1 ^ (0x4599 if b ^ c >> 14 else 0)) & 0x7FFF
    return c


def can(ident, data=b"", remote=None, flip=None):
    """The stuffed bits up to the checksum. remote is the length that a remote frame asks for, flip the number of a bit to damage."""
    n = len(data) if remote is None else remote
    b = [0, *bits(ident, 11, True), int(remote is not None), 0, 0, *bits(n, 4, True)] + [x for v in data for x in bits(v, 8, True)]
    b += bits(crc15(b), 15, True)
    if flip is not None:
        b[flip] ^= 1
    out, run = [], 0
    for x in b:
        run = run + 1 if out and out[-1] == x else 1
        out.append(x)
        if run == 5:
            out.append(1 - x)
            run = 1
    return out


def _ends_stuffed():
    """An identifier whose empty frame needs a stuffed bit after the last bit of its checksum."""
    for i in range(2048):
        b = [0, *bits(i, 11, True), 0, 0, 0, 0, 0, 0, 0]
        c = bits(crc15(b), 15, True)
        f = can(i)
        if len(set(c[-5:])) == 1 and f[-1] != f[-2] and f[-6:-1] == c[-5:]:
            return i


LAST = _ends_stuffed()
LONG = bytes.fromhex("00ff00005aa5ffff")
# (bits, what the host gets, acknowledged, error of the sender's clock)
FRAMES = [(can(0x123, LONG), [0x123, 8, *LONG, 1], True, 4e-3),
          (can(0x7FF, b"\x80\x01", flip=25), [0x7FF, 2, 0x82, 0x01, 0], False, 0.0),
          (can(LAST), [LAST, 0, 1], True, -4e-3),
          (can(0x2AA, b"\x37")[:16] + [0] * 7, [0x2AA, 0], False, 0.0),         # another node stops the frame with an error flag
          (can(0x555, remote=4), [0x555, 0x44, 1], True, -4e-3),
          (can(0x000, b"\x00"), [0x000, 1, 0x00, 1], True, 4e-3)]


def node(w, frames):
    w.drive("peer", "RX", 1)
    yield until(w, 3000)
    need(w.level("TX") == 1, "TX must idle at 1")
    for line, _, good, off in frames:
        t, T = w.now, 60 * (1 + off)
        for k, b in enumerate([*line, 1]):           # the last one is the delimiter after the checksum
            yield ("until", round(t + k * T))
            need(w.level("TX") == 1, f"TX is low in bit {k}")
            w.drive("peer", "RX", b)
            yield ("until", round(t + (k + 0.7) * T))
            need(w.level("TX") == 1, f"TX is low in bit {k}")
        t += (len(line) + 1) * T
        for at in range(0, 90, 3):                   # the acknowledge slot and the delimiter after it
            yield ("until", round(t + at * T / 60))
            level = w.level("TX")
            w.drive("peer", "RX", level)             # the bus shows the chip what it sends
            if not good:
                need(level == 1, "acknowledged a bad frame")
            elif 24 <= at <= 51:
                need(level == 0, f"no acknowledge at clock {at} of its slot")
            elif at >= 84:
                need(level == 1, "the acknowledge is too long")
        for k in range(2, 12):                       # its delimiter, the end of the frame and the shortest gap
            yield ("until", round(t + k * T))
            need(w.level("TX") == 1, "TX is low after the frame")
    yield until(w, 2000)


@task("can_node", {"RX": "in", "TX": "out"}, expect=[x for _, e, _, _ in FRAMES for x in e])
def _(w):
    yield from node(w, FRAMES)
