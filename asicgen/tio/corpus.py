"""Training protocols at 60 MHz, each with an independently written Python checker.

Checkers decode the wires from the protocol's definition and never look at the program.
Families group programs that share a protocol, for leave-one-family-out tests.
"""
from .lang import parse
from .sim import ProtocolError, World, program

PROGRAMS = {}


def corpus(name, family, text, host_in=(), pull=None, limit=2_000_000):
    def wrap(check):
        PROGRAMS[name] = dict(name=name, family=family, prog=parse(text), host_in=list(host_in),
                              pull=pull or {}, limit=limit, check=check)
        return check
    return wrap


def execute(p):
    """Run a program against its checker. Returns (passed, trace)."""
    w, trace, out, seen = World(p["pull"]), [], [], {}

    def peer():
        yield from p["check"](w, seen)
        seen["finished"] = True
    w.run({"dut": program(w, "dut", p["prog"], p["host_in"], out, trace), "peer": peer()}, p["limit"])
    ok = (seen.get("finished", False) and seen.get("got") == seen.get("want")
          and out == seen.get("expect_host", out))
    return ok, trace


def until(w, dt):
    return ("until", w.now + dt)


def bits(v, n, msb=False):
    b = [(v >> i) & 1 for i in range(n)]
    return b[::-1] if msb else b


def value(b, msb=False):
    return sum(x << i for i, x in enumerate(reversed(b) if msb else b))


TEXT = [0x55, 0x00, 0xFF, 0xA7]


@corpus("uart_tx", "uart", """
(let bit 521) (set TX 1)
(loop (pull d) (set TX 0) (adv bit)
  (repeat 8 (set TX (and d 1)) (let d (shr d 1)) (adv bit))
  (set TX 1) (adv bit))""", TEXT)
def _(w, s):
    s["want"], s["got"] = TEXT, []
    for _i in TEXT:
        yield ("wait", "TX", 0)
        t = w.now
        b = []
        for i in range(10):
            yield ("until", t + 260 + round(i * 60e6 / 115200))
            b.append(w.level("TX"))
        if b[0] or not b[9]:
            raise ProtocolError("framing")
        s["got"].append(value(b[1:9]))


@corpus("uart_rx", "uart", """
(let bit 521)
(loop (wait RX 0) (adv 260) (let d 0)
  (repeat 8 (adv bit) (let d (or (shr d 1) (shl (in RX) 7))))
  (adv bit) (push d))""")
def _(w, s):
    s["expect_host"] = TEXT
    w.drive("peer", "RX", 1)
    yield until(w, 1000)
    t = float(w.now)
    for v in TEXT:
        for b in [0, *bits(v, 8), 1]:
            w.drive("peer", "RX", b)
            t += 60e6 / 115200 * 1.01  # sender runs 1% slow
            yield ("until", round(t))


@corpus("spi_master", "spi", """
(set CS 1) (set SCK 0) (adv 8)
(loop (pull d) (set CS 0) (let q 0)
  (repeat 8 (set MOSI (shr d 7)) (let d (shl d 1)) (adv 4)
    (set SCK 1) (let q (or (shl q 1) (in MISO))) (adv 4) (set SCK 0))
  (adv 4) (set CS 1) (push q) (adv 8))""", TEXT)
def _(w, s):
    reply = [0x3C, 0x81, 0x00, 0xFE]
    s["want"], s["got"] = TEXT, []
    out = s["expect_host"] = reply
    yield ("until", 1)
    for v in out:
        yield ("wait", "CS", 0)
        got = []
        for b in bits(v, 8, True):
            w.drive("peer", "MISO", b)
            yield ("wait", "SCK", 1)
            got.append(w.level("MOSI"))
            yield ("wait", "SCK", 0)
        if value(got, True) != TEXT[len(s["got"])]:
            raise ProtocolError("MOSI data")
        s["got"].append(value(got, True))
        yield ("wait", "CS", 1)


@corpus("spi_slave", "spi", """
(loop (wait CS 1) (wait CS 0) (pull q) (let d 0)
  (repeat 8 (set MISO (shr q 7)) (let q (shl q 1)) (wait SCK 1)
    (let d (or (shl d 1) (in MOSI))) (wait SCK 0))
  (push d))""", [0x3C, 0x81])
def _(w, s):
    s["expect_host"] = [0xC5, 0x1A]
    w.drive("peer", "CS", 1)
    w.drive("peer", "SCK", 0)
    yield until(w, 20)
    for v, want in zip(s["expect_host"], [0x3C, 0x81]):
        w.drive("peer", "CS", 0)
        got = []
        for b in bits(v, 8, True):
            w.drive("peer", "MOSI", b)
            yield until(w, 10)
            w.drive("peer", "SCK", 1)
            got.append(w.level("MISO"))
            yield until(w, 10)
            w.drive("peer", "SCK", 0)
        if value(got, True) != want:
            raise ProtocolError("MISO data")
        yield until(w, 10)
        w.drive("peer", "CS", 1)
        yield until(w, 20)


def i2c_peer(w, s, frames, stretch=0):
    """Target device: decodes start/stop, acks writes and serves read data."""
    s["want"], s["got"] = frames["want"], []
    while True:
        yield ("wait", "SDA", 0)
        if not w.level("SCL"):
            raise ProtocolError("SDA fell while SCL low before start")
        read, first = False, True
        while True:
            got = []
            data = bits(frames["read"], 8, True) if read else None
            for i in range(8):
                yield ("wait", "SCL", 0)
                if data:
                    yield until(w, 5)
                    w.drive("peer", "SDA", 0 if data[i] == 0 else None)
                yield ("wait", "SCL", 1)
                v = w.level("SDA")
                got.append(v)
                while w.level("SCL"):
                    if w.level("SDA") != v:
                        if i == 0 and w.level("SDA"):
                            s["got"].append("stop")
                            return
                        raise ProtocolError("SDA changed while SCL high")
                    yield until(w, 5)
            byte = value(got, True)
            yield ("wait", "SCL", 0)
            yield until(w, 5)
            w.drive("peer", "SDA", None if read else 0)
            if stretch:
                w.drive("peer", "SCL", 0)
                yield until(w, stretch)
                w.drive("peer", "SCL", None)
            yield ("wait", "SCL", 1)
            ack = w.level("SDA")
            s["got"].append((byte, ack))
            yield ("wait", "SCL", 0)
            yield until(w, 5)
            w.drive("peer", "SDA", None)
            read = (first and byte & 1) or (read and not ack)
            first = False


I2C_BYTE = """(repeat 8 (oe SDA (xor (shr d 7) 1)) (let d (shl d 1)) (adv 75)
    (oe SCL 0) (wait SCL 1) (adv 75) (oe SCL 1))
  (oe SDA 0) (adv 75) (oe SCL 0) (wait SCL 1) (push (in SDA)) (adv 75) (oe SCL 1)"""


@corpus("i2c_write", "i2c", f"""
(let n 2) (oe SDA 1) (adv 75) (oe SCL 1)
(repeat n (pull d) (let d (and d 255)) {I2C_BYTE})
(oe SDA 1) (adv 75) (oe SCL 0) (wait SCL 1) (adv 75) (oe SDA 0) (adv 75)""", [0xA0, 0x5B])
def _(w, s):
    yield ("until", 0)
    yield from i2c_peer(w, s, {"want": [(0xA0, 0), (0x5B, 0), "stop"], "read": 0}, stretch=200)


@corpus("i2c_read", "i2c", f"""
(oe SDA 1) (adv 75) (oe SCL 1) (pull d) {I2C_BYTE} (let q 0)
(repeat 8 (adv 75) (oe SCL 0) (wait SCL 1) (let q (or (shl q 1) (in SDA))) (adv 75) (oe SCL 1))
(oe SDA 0) (adv 75) (oe SCL 0) (wait SCL 1) (adv 75) (oe SCL 1) (push q)
(oe SDA 1) (adv 75) (oe SCL 0) (wait SCL 1) (adv 75) (oe SDA 0) (adv 75)""", [0xA1])
def _(w, s):
    s["expect_host"] = [0, 0x96]
    yield ("until", 0)
    yield from i2c_peer(w, s, {"want": [(0xA1, 0), (0x96, 1), "stop"], "read": 0x96})


@corpus("onewire_write", "onewire", """
(oe DQ 1) (adv 28800) (oe DQ 0) (adv 4200) (push (in DQ)) (adv 24600)
(loop (pull d)
  (repeat 8 (oe DQ 1) (adv 360) (oe DQ (xor (and d 1) 1)) (let d (shr d 1)) (adv 3240)
    (oe DQ 0) (adv 600)))""", [0xCC, 0x44])
def _(w, s):
    s["expect_host"] = [0]
    got = []
    yield ("wait", "DQ", 0)
    t = w.now
    yield ("wait", "DQ", 1)
    if w.now - t < 480 * 60:
        raise ProtocolError("reset too short")
    yield until(w, 30 * 60)
    w.drive("peer", "DQ", 0)
    yield until(w, 120 * 60)
    w.drive("peer", "DQ", None)
    for _i in range(16):
        yield ("wait", "DQ", 1)
        yield ("wait", "DQ", 0)
        yield until(w, 30 * 60)
        got.append(w.level("DQ"))
    if [value(got[:8]), value(got[8:])] != [0xCC, 0x44]:
        raise ProtocolError("1-Wire data")


@corpus("onewire_read", "onewire", """
(let q 0)
(repeat 8 (oe DQ 1) (adv 180) (oe DQ 0) (adv 540)
  (let q (or (shr q 1) (shl (in DQ) 7))) (adv 3480))
(push q)""")
def _(w, s):
    s["expect_host"] = [0x3A]
    for b in bits(0x3A, 8):
        yield ("wait", "DQ", 0)
        if not b:
            w.drive("peer", "DQ", 0)
        yield until(w, 30 * 60)
        w.drive("peer", "DQ", None)
        yield ("wait", "DQ", 1)


@corpus("ws2812", "ws2812", """
(set DO 0)
(loop (pull d)
  (repeat 8 (set DO 1) (adv 24) (set DO (shr d 7)) (let d (shl d 1)) (adv 24) (set DO 0) (adv 27)))""",
        [0x12, 0xFF, 0x80])
def _(w, s):
    s["want"], s["got"] = [0x12, 0xFF, 0x80], []
    yield ("until", 0)
    for _i in range(3):
        got = []
        for _j in range(8):
            yield ("wait", "DO", 1)
            t = w.now
            yield ("wait", "DO", 0)
            high = (w.now - t) / 60
            if not (0.25 <= high <= 0.55 or 0.65 <= high <= 0.95):
                raise ProtocolError(f"pulse {high} us")
            got.append(int(high > 0.6))
        s["got"].append(value(got, True))


@corpus("manchester_tx", "ethernet", """
(set TX 0)
(loop (pull d)
  (repeat 8 (set TX (xor (and d 1) 1)) (adv 3) (set TX (and d 1)) (let d (shr d 1)) (adv 3)))""",
        [0x55, 0xD5, 0x0F])
def _(w, s):
    s["want"], s["got"] = [0x55, 0xD5, 0x0F], []
    yield ("until", 0)
    for _i in range(3):
        got = []
        for _j in range(8):
            yield until(w, 1)
            a = w.level("TX")
            yield until(w, 3)
            b = w.level("TX")
            yield until(w, 2)
            if a == b:
                raise ProtocolError("no mid-bit edge")
            got.append(b)
        s["got"].append(value(got))


@corpus("usb_ls_tx", "usb", """
(let j 1) (let ones 0) (set DP 0) (set DM 1) (adv 40)
(loop (pull d)
  (repeat 8
    (if (and d 1) (seq (let ones (add ones 1))) (seq (let j (xor j 1)) (let ones 0)))
    (set DP (xor j 1)) (set DM j) (let d (shr d 1)) (adv 40)
    (if (eq ones 6) (seq (let j (xor j 1)) (let ones 0) (set DP (xor j 1)) (set DM j) (adv 40)) (seq))))""",
        [0x80, 0xFF, 0x7E, 0x01])
def _(w, s):
    s["want"], s["got"] = [0x80, 0xFF, 0x7E, 0x01], []
    yield ("until", 40)
    prev, ones, got = 1, 0, []
    while len(got) < 32:
        yield until(w, 20)
        dm = w.level("DM")
        if w.level("DP") == dm:
            raise ProtocolError("not differential")
        bit = int(dm == prev)
        prev = dm
        if ones == 6:
            if bit:
                raise ProtocolError("missing stuffed bit")
            ones = 0
        else:
            ones = ones + 1 if bit else 0
            got.append(bit)
        yield until(w, 20)
    s["got"] = [value(got[i:i + 8]) for i in range(0, 32, 8)]


@corpus("can_tx", "can", """
(let last 1) (let run 0) (set TX 1) (adv 120) (pull d)
(repeat 16
  (let b (and (shr d 15) 1)) (let d (shl d 1))
  (if (eq b last) (seq (let run (add run 1))) (seq (let run 1) (let last b)))
  (set TX b) (adv 60)
  (if (eq run 5) (seq (let last (xor last 1)) (let run 1) (set TX last) (adv 60)) (seq)))
(set TX 1)""", [0x07C1])
def _(w, s):
    s["want"], s["got"] = [0x07C1], []
    yield ("wait", "TX", 0)  # start of frame
    last, run, got = None, 0, []
    while len(got) < 16:
        yield until(w, 30)
        b = w.level("TX")
        if run == 5:
            if b == last:
                raise ProtocolError("missing stuff bit")
            last, run = b, 1
        else:
            run = run + 1 if b == last else 1
            last = b
            got.append(b)
        yield until(w, 30)
    s["got"] = [value(got, True)]


@corpus("nec_ir", "infrared", """
(set IR 0) (pull d) (set IR 1) (repeat 10 (adv 54000))
(set IR 0) (repeat 5 (adv 54000))
(repeat 16 (set IR 1) (adv 33750) (set IR 0) (adv 33750)
  (if (and d 1) (seq (adv 33750) (adv 33750)) (seq)) (let d (shr d 1)))
(set IR 1) (adv 33750) (set IR 0)""", [0xE718], limit=4_000_000)
def _(w, s):
    s["want"], s["got"] = [0xE718], []
    yield ("until", 0)
    yield ("wait", "IR", 1)
    t = w.now
    yield ("wait", "IR", 0)
    if abs((w.now - t) / 60 - 9000) > 200:
        raise ProtocolError("leader mark")
    t = w.now
    yield ("wait", "IR", 1)
    if abs((w.now - t) / 60 - 4500) > 100:
        raise ProtocolError("leader space")
    got = []
    for _i in range(16):
        yield ("wait", "IR", 0)
        t = w.now
        yield ("wait", "IR", 1)
        got.append(int((w.now - t) / 60 > 1100))
    s["got"] = [value(got)]


@corpus("jtag_shift", "jtag", """
(set TCK 0) (set TMS 0) (pull d) (let q 0) (let n 7)
(repeat 8 (set TDI (and d 1)) (let d (shr d 1)) (set TMS (eq n 0)) (let n (sub n 1)) (adv 6)
  (set TCK 1) (let q (or (shr q 1) (shl (in TDO) 7))) (adv 6) (set TCK 0))
(adv 6) (push q)""", [0xB4])
def _(w, s):
    s["expect_host"] = [0x4D]
    yield ("until", 0)
    got, tms = [], []
    for b in bits(0x4D, 8):
        w.drive("peer", "TDO", b)
        yield ("wait", "TCK", 1)
        got.append(w.level("TDI"))
        tms.append(w.level("TMS"))
        yield ("wait", "TCK", 0)
    if value(got) != 0xB4 or tms != [0] * 7 + [1]:
        raise ProtocolError("JTAG shift")


@corpus("swd_request", "swd", """
(set CLK 0) (pull d)
(repeat 8 (set DIO (and d 1)) (let d (shr d 1)) (adv 10) (set CLK 1) (adv 10) (set CLK 0))
(oe DIO 0) (let q 0) (adv 10) (set CLK 1) (adv 10) (set CLK 0)
(repeat 3 (adv 10) (let q (or (shl q 1) (in DIO))) (set CLK 1) (adv 10) (set CLK 0))
(push q)""", [0xA5])
def _(w, s):
    s["expect_host"] = [0b100]  # OK acknowledge, first bit on the wire is 1
    yield ("until", 0)
    got = []
    for _i in range(8):
        yield ("wait", "CLK", 1)
        got.append(w.level("DIO"))
        yield ("wait", "CLK", 0)
    if value(got) != 0xA5:
        raise ProtocolError("request")
    yield ("wait", "CLK", 1)
    for b in (1, 0, 0):
        yield ("wait", "CLK", 0)
        w.drive("peer", "DIO", b)
        yield ("wait", "CLK", 1)
    yield ("wait", "CLK", 0)
    w.drive("peer", "DIO", None)
