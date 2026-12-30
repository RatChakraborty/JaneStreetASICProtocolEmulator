import pytest

from asicgen.tio.corpus import PROGRAMS, execute
from asicgen.tio.lang import parse
from asicgen.tio.sim import ProtocolError


@pytest.mark.parametrize("name", PROGRAMS)
def test_program_speaks_its_protocol(name):
    ok, trace = execute(PROGRAMS[name])
    assert ok and trace


def swap(t, a, b):
    return b if t == a else tuple(swap(x, a, b) if isinstance(x, tuple) else x for x in t)


@pytest.mark.parametrize("name,a,b", [
    ("uart_tx", "(let bit 521)", "(let bit 560)"),
    ("spi_master", "(shr d 7)", "(shr d 6)"),
    ("i2c_write", "(oe SDA 0)", "(oe SDA 1)"),
    ("onewire_write", "(adv 28800)", "(adv 20000)"),
    ("ws2812", "(adv 24)", "(adv 36)"),
    ("manchester_tx", "(adv 3)", "(adv 4)"),
    ("usb_ls_tx", "(eq ones 6)", "(eq ones 5)"),
    ("can_tx", "(eq run 5)", "(eq run 6)"),
    ("nec_ir", "(adv 33750)", "(adv 20000)"),
    ("jtag_shift", "(eq n 0)", "(eq n 1)"),
    ("swd_request", "(shr d 1)", "(shr d 2)"),
])
def test_checkers_reject_broken_programs(name, a, b):
    p = dict(PROGRAMS[name])
    broken = swap(p["prog"], parse(a)[1], parse(b)[1])
    assert broken != p["prog"]
    p["prog"] = broken
    try:
        ok, _ = execute(p)
    except ProtocolError:
        ok = False
    assert not ok


@pytest.mark.parametrize("text", ["(set TX 1", "(set TX 1))", "(", "()", "((set TX 1))", ")"])
def test_unbalanced_parentheses_are_refused(text):
    with pytest.raises(ValueError):
        parse(text)
