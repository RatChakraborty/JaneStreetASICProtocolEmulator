"""The chip evaluator on a fixed-function UART chip, and on broken versions of it."""
import shutil
from pathlib import Path

import pytest

pytest.importorskip("cocotb")
from asicgen.bench import chipbench

CHIP = Path(__file__).parent / "rtl" / "fixture_chip"


def test_a_working_chip_passes_and_missing_programs_fail():
    r = chipbench.run(CHIP, ["uart_duplex", "lin_header"])
    assert r["uart_duplex"]["passed"], r
    assert r["lin_header"] == dict(passed=False, reason="no program", host=[])


@pytest.mark.parametrize("old,new,why", [
    ("^fi[fir][7:0], fi", "~^fi[fir][7:0], fi", "parity"),       # wrong parity sent
    ("^rd, rd[7:0]", "1'b0, rd[7:0]", "host received"),          # parity errors not reported
    ("tb <= 11; tc <= 59", "tb <= 11; tc <= 200", ""),    # start bit too long
    ("16'hBEEF", "16'hBEEE", ""),                                # never runs
    ("assign uio_oe = 0", "assign uio_oe = 8", ""),              # drives a pin that the other side drives
])
def test_broken_chips_fail(tmp_path, old, new, why):
    src = (CHIP / "chip.sv").read_text()
    assert old in src
    (tmp_path / "chip.sv").write_text(src.replace(old, new))
    shutil.copy(CHIP / "programs.json", tmp_path)
    r = chipbench.run(tmp_path, ["uart_duplex"])["uart_duplex"]
    assert not r["passed"] and why in r["reason"], r


@pytest.mark.parametrize("change,message", [
    ({"pins": {"TX": "uo0", "RX": "uio3"}}, "host link"), ({"pins": {"TX": "ui4", "RX": "uio3"}}, "cannot use"),
    ({"pins": {"TX": "uo1"}}, "exactly"), ({"image": [70000]}, "16-bit"), ({"lanes": []}, "lanes")])
def test_bad_programs_are_explained(change, message):
    good = {"pins": {"TX": "uo2", "RX": "uio3"}, "image": [1], "lanes": [{"channel": 0, "entry": 0}]}
    chipbench.check_program("uart_duplex", good)
    with pytest.raises(ValueError, match=message):
        chipbench.check_program("uart_duplex", {**good, **change})
