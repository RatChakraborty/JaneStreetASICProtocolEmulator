"""Unseen protocols for the final comparison, at 60 MHz.

Neither the architect, the ISA miner nor any coder prompt may use this file. Only the
programming agent sees it, one task at a time, and only after a design is finished.

Each task has the text given to that agent and a checker that decodes the wires from the
protocol's definition. Checkers measure from edges they observe, so a design may add
latency. A program that starts must bring its outputs to their idle levels within 300 clocks.
Host values arrive after at least 600 clocks.
"""
from ..tio.corpus import bits, until, value
from ..tio.sim import ProtocolError

TASKS = {}
SETTLE = 300


def task(name, text, pins, host_in=(), expect=(), limit=400_000, idle=()):
    """pins maps a name to out, in, or od (open drain with a pull-up). idle gives inputs that start at 0."""
    def wrap(check):
        TASKS[name] = dict(name=name, text=" ".join(text.split()), pins=pins, host_in=list(host_in),
                           expect=list(expect), limit=limit, check=check, idle=dict.fromkeys(idle, 0))
        return check
    return wrap


def need(ok, why):
    if not ok:
        raise ProtocolError(why)


@task("ps2_rx", """Receive from a PS/2 keyboard. CLK idles at 1 and falls 11 times per frame, at about
12.5 kHz. DAT is valid while CLK is 0. A frame is a start bit 0, 8 data bits with the least significant
first, an odd parity bit and a stop bit 1. For every frame give the host the byte, plus 256 if the parity
bit is wrong. CLK and DAT are open drain, and this program only listens.""",
      {"CLK": "in", "DAT": "in"}, expect=[0x1C, 0xF0, 0x15A, 0x00])
def _(w):
    w.drive("peer", "CLK", 1)
    w.drive("peer", "DAT", 1)
    yield until(w, 2000)
    for v in (0x1C, 0xF0, 0x15A, 0x00):
        odd = 1 ^ (bin(v & 255).count("1") & 1) ^ (v >> 8)
        for b in [0, *bits(v & 255, 8), odd, 1]:
            w.drive("peer", "DAT", b)
            yield until(w, 1200)
            w.drive("peer", "CLK", 0)
            yield until(w, 2400)
            w.drive("peer", "CLK", 1)
            yield until(w, 1200)
        w.drive("peer", "DAT", 1)
        yield until(w, 3000)


@task("i2s_tx", """Send stereo audio over I2S as the bus master. BCLK has a period of 40 clocks and idles
at 0 until the first host value. WS and SD change only when BCLK falls or while it is 0, and the receiver
samples them when BCLK rises. Each host value is one 16-bit sample, alternating left (WS 0) and right
(WS 1), starting with left. The most significant bit follows one BCLK period after WS changes, so the last
bit of a sample is sent in the first period of the next one. There are 16 BCLK periods per sample.
Hold BCLK steady when no value is available.""",
      {"BCLK": "out", "WS": "out", "SD": "out"}, host_in=[0x8001, 0x7FFE, 0xA5C3, 0x0F0F, 0])
def _(w):
    yield until(w, SETTLE)
    need(w.level("BCLK") == 0, "BCLK must idle at 0")
    got, word, prev, last = [], None, None, None
    while len(got) < 4:
        yield ("wait", "BCLK", 1)
        t = w.now
        ws, sd = w.level("WS"), w.level("SD")
        if last is not None and word:
            need(38 <= t - last <= 42 or len(word) == 16, f"BCLK period {t - last}")
        last = t
        if ws != prev:
            if prev is None:
                need(ws == 0, "the first sample must be left")
            elif word is not None:
                need(len(word) == 15, f"{len(word) + 1} bits in a sample")
                got.append(value([*word, sd], True))
            word, prev = [], ws
        else:
            word.append(sd)
        yield ("wait", "BCLK", 0)
        need(17 <= w.now - t <= 23, f"BCLK high for {w.now - t}")
    need(got == [0x8001, 0x7FFE, 0xA5C3, 0x0F0F], f"samples {[hex(x) for x in got]}")


@task("dmx_tx", """Send one DMX512 packet. TX idles at 1. When the first host value arrives, send a break
(TX 0 for 100 to 120 microseconds) and then a mark (TX 1 for 12 to 20 microseconds). Then send that host value
and every later one as a serial frame at 250 kbit/s, which is 240 clocks per bit: start bit 0, 8 data bits
with the least significant first, and two stop bits 1.""",
      {"TX": "out"}, host_in=[0, 0x81, 0xFF, 0x3A])
def _(w):
    yield until(w, SETTLE)
    need(w.level("TX") == 1, "TX must idle at 1")
    yield ("wait", "TX", 0)
    t = w.now
    yield ("wait", "TX", 1)
    need(5950 <= w.now - t <= 7250, f"break of {w.now - t} clocks")
    t = w.now
    got = []
    for i in range(4):
        yield ("wait", "TX", 0)
        if i == 0:
            need(710 <= w.now - t <= 1210, f"mark of {w.now - t} clocks")
        t, b = w.now, []
        for k in range(11):
            yield ("until", t + 120 + 240 * k)
            b.append(w.level("TX"))
        need(b[0] == 0 and b[9:] == [1, 1], "framing")
        got.append(value(b[1:9]))
    need(got == [0, 0x81, 0xFF, 0x3A], f"slots {got}")


@task("mdio_read", """Read a register over Ethernet management (MDIO, clause 22). MDC is an output that idles
at 0 with a period of at least 24 clocks. MDIO is shared: drive it low or release it, a pull-up makes it 1. The host value
holds 14 bits: start 01, opcode 10, 5 bits of PHY address and 5 of register address. Send 32 ones,
then these 14 bits, most significant first, with MDIO stable around each rising edge of MDC. Then
release MDIO for two more MDC periods, in the second of which the device drives 0. In the next 16 periods it sends the
data, most significant bit first. The device changes MDIO up to 18 clocks after a rising edge of MDC, and
each of its bits must be sampled just before or at the following rising edge. Give the 16-bit data to the host.""",
      {"MDC": "out", "MDIO": "od"}, host_in=[0b01_10_00101_10010], expect=[0x2C5A])
def _(w):
    yield until(w, SETTLE)
    need(w.level("MDC") == 0, "MDC must idle at 0")
    got, last = [], None
    data = [0, *bits(0x2C5A, 16, True)]
    for k in range(64):
        yield ("wait", "MDC", 1)
        need(last is None or w.now - last >= 24, "MDC too fast")
        last = w.now
        if k < 46:
            v = w.level("MDIO")
            got.append(v)
            yield until(w, 2)
            need(w.level("MDIO") == v, "MDIO changed at the clock edge")
        elif k < 63:
            yield until(w, 18 if k % 2 else 8)
            w.drive("peer", "MDIO", 0 if data[k - 46] == 0 else None)
        yield ("wait", "MDC", 0)
    yield until(w, 10)
    w.drive("peer", "MDIO", None)
    need(got[:32] == [1] * 32, "preamble")
    need(value(got[32:], True) == 0b01_10_00101_10010, "frame bits")


@task("lin_header", """Send LIN headers at 19200 bit/s, which is 3125 clocks per bit. TX idles at 1. For each host value, a 6-bit
identifier: send a break of 13 to 16 bit times at 0, a delimiter of 1 to 2 bit times at 1, then two serial
frames, each with start bit 0, 8 data bits least significant first and stop bit 1. The first carries 0x55. The second carries
the identifier in bits 0 to 5, bit 6 = ID0 xor ID1 xor ID2 xor ID4 and bit 7 = not (ID1 xor ID3 xor ID4 xor
ID5).""", {"TX": "out"}, host_in=[0x3C, 0x11], limit=1_000_000)
def _(w):
    yield until(w, SETTLE)
    for ident in (0x3C, 0x11):
        need(w.level("TX") == 1, "TX must idle at 1")
        yield ("wait", "TX", 0)
        t = w.now
        yield ("wait", "TX", 1)
        need(12.95 <= (w.now - t) / 3125 <= 16.05, "break length")
        t, got = w.now, []
        for i in range(2):
            yield ("wait", "TX", 0)
            if i == 0:
                need(0.95 <= (w.now - t) / 3125 <= 2.05, "delimiter length")
            t, b = w.now, []
            for k in range(10):
                yield ("until", t + 1562 + 3125 * k)
                b.append(w.level("TX"))
            need(b[0] == 0 and b[9] == 1, "framing")
            got.append(value(b[1:9]))
        i = bits(ident, 6)
        want = ident | (i[0] ^ i[1] ^ i[2] ^ i[4]) << 6 | (1 ^ i[1] ^ i[3] ^ i[4] ^ i[5]) << 7
        need(got == [0x55, want], f"frames {[hex(x) for x in got]}, wanted 0x55 and {want:#x}")


@task("quadrature", """Decode a quadrature encoder. A and B change one at a time, at least 120 clocks
apart. Keep a 16-bit position that starts at 0. Going from A=0,B=0 to A=1,B=0 to A=1,B=1 to A=0,B=1 and back to
A=0,B=0 adds 1 per change, and the opposite order subtracts 1. After every change give the new position to
the host. Both inputs are 0 at the start.""", {"A": "in", "B": "in"},
      expect=[1, 2, 3, 4, 5, 6, 5, 4, 3, 2, 1, 0, 0xFFFF, 0xFFFE], limit=60_000, idle="AB")
def _(w):
    ring = [(0, 0), (1, 0), (1, 1), (0, 1)]
    w.drive("peer", "A", 0)
    w.drive("peer", "B", 0)
    yield until(w, 2000)
    pos = 0
    for step in [1] * 6 + [-1] * 8:
        pos += step
        a, b = ring[pos % 4]
        w.drive("peer", "A", a)
        w.drive("peer", "B", b)
        yield until(w, 120 if pos % 3 else 700)


@task("dht_read", """Read a DHT22 humidity sensor on one open-drain wire that a pull-up holds at 1. Each host value
requests one reading. Hold DATA low for 1 to 2 ms (60000 to 65000 clocks) and release it. After 20 to 40
microseconds the sensor pulls it low for 80 microseconds and releases it for 80. It then sends 40 bits, most
significant first. Each is low for 50 microseconds and then high for 26 microseconds (0) or 70 (1). After
the last bit DATA is low for 50 microseconds. Give the host the five bytes in order.""", {"DATA": "od"}, host_in=[1],
      expect=[0x02, 0x8C, 0x01, 0x5F, 0xEE])
def _(w):
    yield until(w, SETTLE)
    need(w.level("DATA") == 1, "DATA must be released before a request")
    yield ("wait", "DATA", 0)
    t = w.now
    yield ("wait", "DATA", 1)
    need(59_900 <= w.now - t <= 65_100, f"request of {w.now - t} clocks")
    yield until(w, 1800)

    def low(us):
        w.drive("peer", "DATA", 0)
        yield until(w, us * 60)
        w.drive("peer", "DATA", None)
    yield from low(80)
    yield until(w, 80 * 60)
    for byte in (0x02, 0x8C, 0x01, 0x5F, 0xEE):
        for b in bits(byte, 8, True):
            yield from low(50)
            yield until(w, (70 if b else 26) * 60)
            need(w.level("DATA") == 1, "DATA driven during a reply")
    yield from low(50)


@task("qspi_read", """Read four bytes from a serial flash with a quad output read. CS idles at 1 and SCK at 0. When the two host values
have arrived, lower CS and send their 32 bits on IO0, first value first, most significant bit first. The flash samples
IO0 when SCK rises. Then release IO0 and send 8 more SCK pulses. In the 8 after that, the flash
returns four bytes on IO3 to IO0, the high half of each byte first, with IO3 the most significant. It changes them up
to 3 clocks after SCK falls, starting with the falling edge of the eighth of those pulses, so sample them at or just before SCK rises. SCK stays high and
low for at least 4 clocks each. Give the four bytes to the host, then raise CS.""",
      {"CS": "out", "SCK": "out", "IO0": "od", "IO1": "in", "IO2": "in", "IO3": "in"},
      host_in=[0x6B12, 0x3456], expect=[0xDE, 0x07, 0x5A, 0xF1])
def _(w):
    yield until(w, SETTLE)
    need(w.level("CS") == 1 and w.level("SCK") == 0, "idle levels")
    yield ("wait", "CS", 0)
    got, edge = [], w.now
    nibbles = [n for b in (0xDE, 0x07, 0x5A, 0xF1) for n in (b >> 4, b & 15)]
    for k in range(48):
        yield ("wait", "SCK", 1)
        need(k == 0 or w.now - edge >= 4, "SCK low too short")
        edge = w.now
        need(w.level("CS") == 0, "CS rose early")
        if k < 32:
            got.append(w.level("IO0"))
        yield ("wait", "SCK", 0)
        need(w.now - edge >= 4, "SCK high too short")
        edge = w.now
        if 39 <= k < 47:
            yield until(w, 3)
            for i in range(4):
                b = nibbles[k - 39] >> i & 1
                w.drive("peer", f"IO{i}", None if i == 0 and b else b)
    for i in range(4):
        w.drive("peer", f"IO{i}", None)
    need(value(got, True) == 0x6B123456, "command and address")
    yield ("wait", "CS", 1)


@task("lcd8080", """Write to a display over an 8080 parallel bus. WR idles at 1. For each host value, set DC to its bit 8
and D7 to D0 to its bits 7 to 0, then pulse WR low for 4 to 60 clocks. The display reads DC and the data when WR rises.
They must be stable for at least 2 clocks before that edge and 2 after it.""",
      {"WR": "out", "DC": "out", **{f"D{i}": "out" for i in range(8)}}, host_in=[0x02A, 0x100, 0x1FF, 0x155, 0x02C])
def _(w):
    yield until(w, SETTLE)
    need(w.level("WR") == 1, "WR must idle at 1")

    def bus():
        return w.level("DC") << 8 | sum(w.level(f"D{i}") << i for i in range(8))
    got = []
    for _i in range(5):
        yield ("wait", "WR", 0)
        t, seen = w.now, [bus(), bus()]
        while w.level("WR") == 0:
            seen.append(bus())
            yield until(w, 1)
            need(w.now - t <= 61, "WR low too long")
        need(w.now - t >= 4, "WR low too short")
        yield until(w, 1)
        need(bus() == seen[-1] == seen[-2], "data changed around the rising edge of WR")
        got.append(seen[-1])
    need(got == [0x02A, 0x100, 0x1FF, 0x155, 0x02C], f"wrote {[hex(x) for x in got]}")


@task("wiegand_tx", """Send a 26-bit Wiegand code. D0 and D1 idle at 1. A 0 bit is a low pulse on D0 and a 1 bit a low pulse
on D1. Pulses last 40 to 60 microseconds and start 400 to 600 microseconds apart. The two host values hold
24 data bits: the low 8 bits of the first and then all 16 of the second, most significant bit first. Before them
send a parity bit that makes the first 13 bits have an even number of ones, and after them one that
makes the last 13 bits have an odd number.""", {"D0": "out", "D1": "out"}, host_in=[0x5B, 0x12C7],
      limit=1_500_000)
def _(w):
    yield until(w, SETTLE)
    need(w.level("D0") == w.level("D1") == 1, "idle levels")
    got, last = [], None
    while len(got) < 26:
        while w.level("D0") and w.level("D1"):
            yield until(w, 10)
        t = w.now
        need(w.level("D0") != w.level("D1"), "both lines low")
        need(last is None or 23_900 <= t - last <= 36_100, f"pulses {t - (last or 0)} clocks apart")
        last = t
        got.append(int(w.level("D1") == 0))
        pin = "D1" if got[-1] else "D0"
        yield ("wait", pin, 1)
        need(2380 <= w.now - t <= 3620, f"pulse of {w.now - t} clocks")
    d = bits(0x5B12C7, 24, True)
    need(got == [sum(d[:12]) & 1, *d, 1 ^ sum(d[12:]) & 1], "bits")


@task("uart_duplex", """Send and receive serial frames at 1 Mbit/s at the same time, which is 60 clocks per bit: start bit 0, 8 data
bits least significant first, even parity, stop bit 1. TX idles at 1. Send each host value on TX. Give each byte
received on RX to the host, plus 256 if its parity is wrong. Frames on RX can start at any time, also
during a transmission.""", {"TX": "out", "RX": "in"}, host_in=[0x5A, 0x01, 0xFF, 0x80], expect=[0xC3, 0x10F, 0x00])
def _(w):
    w.drive("peer", "RX", 1)
    yield until(w, SETTLE)
    need(w.level("TX") == 1, "TX must idle at 1")
    yield ("wait", "TX", 0)
    start = w.now
    rx, t = [], start + 97
    for v in (0xC3, 0x10F, 0x00):
        odd = bin(v & 255).count("1") & 1
        for b in [0, *bits(v & 255, 8), odd ^ v >> 8, 1, 1]:
            rx.append((t, b))
            t += 60
        t += 13
    got, frame, n = [], start, 0
    b = []
    while len(got) < 4 or rx:
        if len(got) < 4 and frame is not None:
            nxt = frame + 30 + 60 * n
        elif len(got) < 4 and w.level("TX") == 0:
            frame, n, b = w.now, 0, []
            continue
        else:
            nxt = w.now + 1
        if rx and rx[0][0] <= nxt:
            yield ("until", max(w.now, rx[0][0]))
            w.drive("peer", "RX", rx.pop(0)[1])
            continue
        yield ("until", nxt)
        if frame is not None and nxt == frame + 30 + 60 * n:
            b.append(w.level("TX"))
            n += 1
            if n == 11:
                need(b[0] == 0 and b[10] == 1, "framing")
                need(sum(b[1:10]) % 2 == 0, "parity")
                got.append(value(b[1:9]))
                frame = None
    need(got == [0x5A, 0x01, 0xFF, 0x80], f"sent {got}")
