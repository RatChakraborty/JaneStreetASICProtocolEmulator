"""Protocols added after the four-lane design was finished, to show more of what the chip can do.

They were not part of the comparison, and the programs for them were written with these checkers at hand. A checker decodes the wires from
the protocol's definition and holds the program to the limits of the standard. Times are in clocks of 60 MHz.
"""
import zlib

from ..tio.corpus import bits, until, value
from .hidden import SETTLE, need

TASKS = {}


def task(name, pins, host_in=(), expect=(), limit=200_000, idle=()):
    def wrap(check):
        TASKS[name] = dict(name=name, pins=pins, host_in=list(host_in), expect=list(expect), limit=limit, check=check,
                           idle=dict.fromkeys(idle, 0))
        return check
    return wrap


def together(w, *agents):
    """Run several checkers side by side, looking at every clock. Returns when each was first and last busy."""
    state, seen = {i: ("until", 0) for i in range(len(agents))}, {}
    while state:
        for i in list(state):
            while i in state and (state[i][0] == "until" and state[i][1] <= w.now or state[i][0] == "wait" and w.level(state[i][1]) == state[i][2]):
                try:
                    if state[i][0] == "wait":
                        seen.setdefault(i, [w.now, 0])[1] = w.now
                    state[i] = next(agents[i])
                except StopIteration:
                    del state[i]
        if state:
            yield until(w, 1)
    return seen


# SPI modes 1 to 3. Mode 0 is among the visible tasks.
def spi(mode):
    cpol, cpha = mode >> 1, mode & 1

    def check(w):
        yield until(w, SETTLE)
        need(w.level("CS") == 1 and w.level("SCK") == cpol, "CS must idle at 1 and SCK at its idle level")
        for want, answer in ((0xA7, 0x3C), (0x01, 0x81), (0xFE, 0x7E)):
            yield ("wait", "CS", 0)
            need(w.level("SCK") == cpol, "SCK is not idle when CS falls")
            out, got, last = bits(answer, 8, True), [], None
            if not cpha:
                w.drive("peer", "MISO", out[0])
            for k in range(8):
                yield ("wait", "SCK", 1 - cpol)
                need(w.level("CS") == 0, "CS rose too early")
                need(last is None or w.now - last <= 20, "slower than 3 MHz")
                last = w.now
                if cpha:
                    w.drive("peer", "MISO", out[k])
                else:
                    got.append(w.level("MOSI"))
                    yield until(w, 2)
                    need(w.level("MOSI") == got[-1], "MOSI changes at the edge that samples it")
                yield ("wait", "SCK", cpol)
                if cpha:
                    got.append(w.level("MOSI"))
                    yield until(w, 2)
                    need(w.level("MOSI") == got[-1], "MOSI changes at the edge that samples it")
                elif k < 7:
                    w.drive("peer", "MISO", out[k + 1])
            yield ("wait", "CS", 1)
            need(w.level("SCK") == cpol, "SCK is not idle when CS rises")
            need(value(got, True) == want, f"MOSI {value(got, True):#x}, wanted {want:#x}")
    return check


for _m in (1, 2, 3):
    task(f"spi_mode{_m}", {"CS": "out", "SCK": "out", "MOSI": "out", "MISO": "in"}, [0xA7, 0x01, 0xFE], [0x3C, 0x81, 0x7E])(spi(_m))


# The chip as an I2C target at address 0x42, with a controller at 400 kHz.
@task("i2c_target", {"SDA": "od", "SCL": "od"}, [0x3C, 0xC5], [0x10, 0xA5])
def _(w):
    def pin(name, v):
        w.drive("peer", name, None if v else 0)

    def clock():
        """One SCL pulse. Returns SDA in the middle of it, and makes sure that it is steady."""
        yield until(w, 78)
        pin("SCL", 1)
        yield ("wait", "SCL", 1)                  # the target may hold it low
        seen = set()
        for _ in range(6):
            yield until(w, 10)
            seen.add(w.level("SDA"))
        need(len(seen) == 1, "SDA changed while SCL was high")
        pin("SCL", 0)
        yield until(w, 18)
        return seen.pop()

    def start():
        pin("SDA", 1)
        yield until(w, 78)
        pin("SCL", 1)
        yield ("wait", "SCL", 1)
        yield until(w, 40)
        need(w.level("SDA") == 1, "SDA is held low")
        pin("SDA", 0)
        yield until(w, 40)
        pin("SCL", 0)
        yield until(w, 18)

    def write(v):
        for b in bits(v, 8, True):
            pin("SDA", b)
            yield from clock()
        pin("SDA", 1)
        return (yield from clock())

    def read(ack):
        got = []
        pin("SDA", 1)
        for _ in range(8):
            got.append((yield from clock()))
        pin("SDA", ack)
        yield from clock()
        return value(got, True)

    def stop():
        pin("SDA", 0)
        yield until(w, 78)
        pin("SCL", 1)
        yield ("wait", "SCL", 1)
        yield until(w, 40)
        pin("SDA", 1)
        yield until(w, 90)
        need(w.level("SDA") == 1 and w.level("SCL") == 1, "the bus is not free after stop")

    yield until(w, 2000)
    need(w.level("SDA") == 1 and w.level("SCL") == 1, "the bus must be free at first")
    yield from start()
    need((yield from write(0x21 << 1)) == 1, "answered to another address")
    yield from write(0x84)                        # data for the other device that looks like our address
    yield from stop()
    yield from start()
    for v in (0x84, 0x10, 0xA5):
        need((yield from write(v)) == 0, f"no acknowledge for {v:#x}")
    yield from start()                            # repeated start
    need((yield from write(0x85)) == 0, "no acknowledge for the read address")
    got = [(yield from read(0)), (yield from read(1))]
    need(got == [0x3C, 0xC5], f"read {got}")
    yield from stop()


# The chip as an I2C controller in standard mode: write a register number, repeated start, read two bytes.
def i2c_device(w, name_sda="SDA", name_scl="SCL", stretch=0, limits=(282, 240, 240, 282, 240), answers=(), log=None):
    """An acknowledging device. limits: SCL low, SCL high, start hold, start setup, stop setup."""
    low, high, hold, setup, stop_setup = limits
    sda, scl = (lambda: w.level(name_sda)), (lambda: w.level(name_scl))
    answers = list(answers)
    yield ("wait", name_sda, 0)
    need(scl() == 1, "SDA fell while SCL was low before the start")
    start = w.now
    while True:                                   # one round per start
        log.append("start")
        yield ("wait", name_scl, 0)
        need(w.now - start >= hold, f"start held for {w.now - start} clocks")
        fell, reading, first, again = w.now, False, True, False
        while not again:
            need(answers or not reading, "read more bytes than wanted")
            got, data = [], bits(answers.pop(0), 8, True) if reading else [1] * 8
            for i in range(8):
                yield until(w, 18)
                w.drive("peer", name_sda, None if data[i] else 0)
                yield ("wait", name_scl, 1)
                rose, v = w.now, sda()
                need(rose - fell >= low, f"SCL low for {rose - fell} clocks")
                while scl():
                    if sda() != v:
                        need(i == 0, "SDA changed while SCL was high")
                        if v:
                            need(w.now - rose >= setup, f"repeated start after {w.now - rose} clocks")
                            start, again = w.now, True
                            break
                        need(w.now - rose >= stop_setup, f"stop after {w.now - rose} clocks")
                        log.append("stop")
                        return
                    yield until(w, 1)
                if again:
                    break
                need(w.now - rose >= high, f"SCL high for {w.now - rose} clocks")
                fell = w.now
                got.append(v)
            if again:
                break
            yield until(w, 18)
            w.drive("peer", name_sda, None if reading else 0)
            if stretch:
                w.drive("peer", name_scl, 0)
                yield until(w, stretch)
                w.drive("peer", name_scl, None)
            yield ("wait", name_scl, 1)
            rose = w.now
            need(rose - fell >= low, f"SCL low for {rose - fell} clocks")
            ack = sda()
            log.append((value(got, True), ack))
            yield ("wait", name_scl, 0)
            need(w.now - rose >= high, f"SCL high for {w.now - rose} clocks")
            fell = w.now
            yield until(w, 18)
            w.drive("peer", name_sda, None)
            reading = bool(got[7]) if first else reading and not ack
            first = False


@task("i2c_100k", {"SDA": "od", "SCL": "od"}, [0x90, 0x05, 0x91], [0, 0, 0, 0x19, 0x80])
def _(w):
    log = []
    yield until(w, SETTLE)
    yield from i2c_device(w, stretch=900, answers=[0x19, 0x80], log=log)
    want = ["start", (0x90, 0), (0x05, 0), "start", (0x91, 0), (0x19, 0), (0x80, 1), "stop"]
    need(log == want, f"the bus carried {log}")


# USB low speed, received. The bit clock of the sender is off by 1.25%, close to the 1.5% a device may have.
def crc16(data):
    c = 0xFFFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = c >> 1 ^ (0xA001 if c & 1 else 0)
    return c ^ 0xFFFF


REPORT = [0x00, 0xFF, 0xFF, 0x7E, 0x3F, 0xFC]
DATA0 = [0xC3, *REPORT, crc16(REPORT) & 255, crc16(REPORT) >> 8]


def pairs(packet):
    """How the program gives a packet to the host."""
    return [int.from_bytes(packet[i:i + 2], "little") if i + 1 < len(packet) else 256 + packet[i] for i in range(0, len(packet), 2)] + [512] * (1 - len(packet) % 2)


SHORT = [0x4B, 0x00, 0x00, 0x00]


@task("usb_ls_rx", {"DP": "in", "DM": "in"}, expect=[*pairs(DATA0), *pairs([0xD2]), *pairs(SHORT)], idle=("DP",))
def _(w):
    yield until(w, 3000)
    for packet, period in ((DATA0, 40.5), ([0xD2], 39.5), (SHORT, 39.5)):
        line, j, ones = [], 1, 0
        for b in (b for v in (0x80, *packet) for b in bits(v, 8)):
            j ^= 1 - b
            line.append((1 - j, j))
            ones = ones + 1 if b else 0
            if ones == 6:
                j, ones = 1 - j, 0
                line.append((1 - j, j))
        line += [(0, 0), (0, 0), (0, 1)]
        t = w.now
        for k, (dp, dm) in enumerate(line):
            yield ("until", t + round(k * period))
            w.drive("peer", "DP", dp)
            yield until(w, 1)                     # the two wires do not change together
            w.drive("peer", "DM", dm)
        yield until(w, 3000)


# 10BASE-T: a complete Ethernet frame, an ARP request.
ARP = bytes.fromhex("ffffffffffff 020000000001 0806 0001 0800 06 04 0001 020000000001 c0a80002 000000000000 c0a80001".replace(" ", ""))
FRAME = ARP + bytes(60 - len(ARP))


@task("ethernet_tx", {"TX": "out"}, [1, 1])
def _(w):
    yield until(w, SETTLE)
    need(w.level("TX") == 0, "TX must idle at 0")
    ended = None
    for _ in range(2):
        yield ("wait", "TX", 1)                   # the middle of the first bit, which is a 1
        t, got = w.now, [1]
        need(ended is None or t - 3 - ended >= 576, "the gap between frames is shorter than 9.6 us")
        for k in range(1, 8 * (8 + len(FRAME) + 4)):
            half = []
            for at in (-2, 1):
                yield ("until", t + 6 * k + at)
                half.append(w.level("TX"))
            need(half[0] != half[1], f"no edge in the middle of bit {k}")
            got.append(half[1])
        data = bytes(value(got[i:i + 8]) for i in range(0, len(got), 8))
        need(data[:8] == b"\x55" * 7 + b"\xd5", f"preamble {data[:8].hex()}")
        need(data[8:-4] == FRAME, f"frame {data[8:-4].hex()}")
        need(int.from_bytes(data[-4:], "little") == zlib.crc32(FRAME), "wrong checksum")
        last = t + 6 * (len(got) - 1)
        for at in range(4, 18):
            yield ("until", last + at)
            need(w.level("TX") == 1, "the end of the frame must stay high for 250 ns")
        yield ("wait", "TX", 0)
        ended = w.now


# Four different protocols at the same time, one per lane.
SENT, HEARD = [0x55, 0x00, 0xC3, 0x7F], [0xA6, 0x01, 0xF0, 0x39]
LEDS = [(0x1234 + 0x2F1B * k) & 0xFFFF for k in range(12)]
SCREEN = [0x78, 0x00, 0x8D, 0x14, 0xAF, 0xA5]


@task("four_at_once", {"TX": "out", "RX": "in", "LED": "out", "SDA": "od", "SCL": "od"}, SENT, HEARD)
def _(w):
    log = []

    def uart_out():
        for v in SENT:
            yield ("wait", "TX", 0)
            t, got = w.now, []
            for k in range(1, 10):
                yield ("until", t + round(520.83 * (k + 0.5)))
                got.append(w.level("TX"))
            need(got[8] == 1 and value(got[:8]) == v, f"UART sent {got}")

    def uart_in():
        yield until(w, 1500)
        for v in HEARD:
            t = w.now
            for k, b in enumerate([0, *bits(v, 8), 1]):
                w.drive("peer", "RX", b)
                yield ("until", t + round(520.83 * (k + 1)))
                yield ("wait", "RX", b)

    def leds():
        got, rose = [], None
        for _ in range(16 * len(LEDS)):
            yield ("wait", "LED", 1)
            need(rose is None or 66 <= w.now - rose <= 84, "LED bit period")
            rose = w.now
            yield ("wait", "LED", 0)
            high = w.now - rose
            need(15 <= high <= 33 or 39 <= high <= 57, f"LED pulse of {high} clocks")
            got.append(int(high > 36))
        got = [value(got[i:i + 16], True) for i in range(0, len(got), 16)]
        need(got == LEDS, f"LED data {got}")

    yield until(w, 60)
    seen = yield from together(w, uart_out(), uart_in(), leds(), i2c_device(w, limits=(78, 36, 36, 36, 36), log=log))
    need(log == ["start", *((v, 0) for v in SCREEN), "stop"], f"I2C carried {log}")
    need(len(seen) == 4 and max(a for a, _ in seen.values()) + 5000 < min(b for _, b in seen.values()), f"not at the same time: {seen}")
