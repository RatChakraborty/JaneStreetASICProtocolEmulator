"""The mining corpus as chip tasks, for developing a design. Checkers are the corpus's own,
except two that relied on a program starting at clock 0."""
from ..tio.corpus import PROGRAMS, until, value
from ..tio.sim import ProtocolError

KINDS = {"uart_tx": "TX:out", "uart_rx": "RX:in", "spi_master": "CS:out SCK:out MOSI:out MISO:in",
         "spi_slave": "CS:in SCK:in MOSI:in MISO:out", "i2c_write": "SDA:od SCL:od", "i2c_read": "SDA:od SCL:od",
         "onewire_write": "DQ:od", "onewire_read": "DQ:od", "ws2812": "DO:out", "manchester_tx": "TX:out",
         "usb_ls_tx": "DP:out DM:out", "can_tx": "TX:out", "nec_ir": "IR:out",
         "jtag_shift": "TCK:out TMS:out TDI:out TDO:in", "swd_request": "CLK:out DIO:od"}


def manchester(w, s):
    s["want"], s["got"], bits = [0x55, 0xD5, 0x0F], [], []
    yield ("wait", "TX", 1)  # the middle of the first bit, which is a 1
    t = w.now
    for k in range(24):
        if k:
            yield ("until", t + 6 * k - 2)
            a = w.level("TX")
        yield ("until", t + 6 * k + 1)
        b = w.level("TX")
        if k and a == b:
            raise ProtocolError("no mid-bit edge")
        bits.append(b)
    s["got"] = [value(bits[i:i + 8]) for i in range(0, 24, 8)]


def usb(w, s):
    s["want"], s["got"] = [0x80, 0xFF, 0x7E, 0x01], []
    yield ("wait", "DP", 1)
    t, k, prev, ones, got = w.now, 0, 1, 0, []
    while len(got) < 32:
        yield ("until", t + 20 + 40 * k)
        k += 1
        dm = w.level("DM")
        if w.level("DP") == dm:
            raise ProtocolError("not differential")
        bit, prev = int(dm == prev), dm
        if ones == 6:
            if bit:
                raise ProtocolError("missing stuffed bit")
            ones = 0
        else:
            ones = ones + 1 if bit else 0
            got.append(bit)
    s["got"] = [value(got[i:i + 8]) for i in range(0, 32, 8)]


def _wrap(p):
    inner = {"manchester_tx": manchester, "usb_ls_tx": usb}.get(p["name"], p["check"])
    seen = {}

    def check(w):
        # The SPI master here does not wait for the slave, so the host needs time to fill its FIFO first.
        yield until(w, 6000 if p["name"] == "spi_slave" else 300)
        yield from inner(w, seen)
        if seen.get("got") != seen.get("want"):
            raise ProtocolError(f"decoded {seen.get('got')}, wanted {seen.get('want')}")
    return check


def expected(p):
    """What the host must receive, from running the corpus program in the timed-I/O simulator."""
    from ..tio.sim import World, program
    w, out, seen = World(p["pull"]), [], {}
    w.run({"dut": program(w, "dut", p["prog"], p["host_in"], out, []), "peer": p["check"](w, seen)}, p["limit"])
    return out


TASKS = {n: dict(name=n, pins=dict(x.split(":") for x in KINDS[n].split()), host_in=p["host_in"], expect=expected(p),
                 limit=p["limit"] + 50_000, check=_wrap(p)) for n, p in PROGRAMS.items()}
