"""The four-lane design: RTL against its Python model, and its programs against the visible protocols."""
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from asicgen.bench import chipbench, extra, hidden, visible

HERE = Path(__file__).resolve().parent.parent / "designs" / "four_lane"
sys.path.insert(0, str(HERE))
import asm  # noqa: E402
import lockstep  # noqa: E402


@pytest.mark.parametrize("seed", range(4))
def test_rtl_matches_model(seed):
    error, kinds = lockstep.main(100, seed)
    assert error is None and kinds == 128


BUGS = [("spare[16] | &spare[15:0] ? 16'hffff : ", ""), ("el <= 16'd4", "el <= 16'd3"), ("if (spare[16:0] != 0) late <= 1;", ""),
        ("spare[15:0] + {15'b0, timed}", "spare[15:0]"), ("a != 16'd1", "a != 16'd0"), ("a[15] != y[15] ? a[15]", "a[15] != y[15] ? y[15]"),
        ("val[7] <= side_bit", "val[7] <= ~side_bit"), ("~(timeout & ~level_ok)", "1"),
        ("ins[10] & el >= a", "ins[10] & el > a"), ("par ^ (ins[12] ? ibit : obit)", "par ^ obit"),
        ("if (el != 16'hffff) el", "el"), ("{ins[5:0], a[9:0]}", "{ins[5:0], 10'b0}"),
        ("flag <= fout_ok", "flag <= fin_ok"), ("drv[ins[2:0]] <= 0;", "")]


@pytest.mark.parametrize("old,new", BUGS)
def test_lockstep_catches(old, new, tmp_path):
    rtl = (HERE / "lane.sv").read_text()
    assert old in rtl
    (tmp_path / "lane.sv").write_text(rtl.replace(old, new, 1))
    assert lockstep.main(400, 0, tmp_path / "lane.sv")[0]


GROUPS = [(which, names[i::3]) for which, names in (("visible", list(visible.TASKS)), ("hidden", list(hidden.TASKS)), ("extra", list(extra.TASKS))) for i in range(3)]


@pytest.mark.parametrize("which,names", GROUPS)
def test_programs(which, names):
    where = HERE / ("programs" if which == "visible" else which)
    progs = {n: asm.assemble((where / f"{n}.s").read_text()) for n in names}
    res = chipbench.run(HERE, names, jobs=2, which=which, programs=progs)
    assert {n: r["reason"] for n, r in res.items() if not r["passed"]} == {}


BROKEN = [("spi_mode1", "ck1 t", "ck1 inv t"), ("spi_mode3", "set SCK, 1\n", "set SCK, 0\n"),
          ("i2c_target", "0x42", "0x21"), ("i2c_target", "  bz d, send", "  jmp send"),
          ("i2c_100k", "tick 300", "tick 230"), ("i2c_100k", "  eq r5, left, 1", "  li r5, 0"),
          ("usb_ls_rx", "eq r5, ones, 6\n  li ones, 0\n  bnz", "li r5, 0\n  li ones, 0\n  bnz"),
          ("usb_ls_rx", "add lim, lim, 40", "add lim, lim, 48"), ("ethernet_tx", "li d, 0x0608", "li d, 0x0600"),
          ("ethernet_tx", "adv 600", "adv 500"), ("four_at_once", "li d, 0x14", "li d, 0x15"), ("four_at_once", "0x2F1B", "0x2F1C")]


def test_extra_checkers_reject_broken_programs():
    """Each of these changes breaks the protocol, so a checker that still passes would prove nothing."""
    let_through = []

    def one(b):
        name, old, new = b
        text = (HERE / "extra" / f"{name}.s").read_text()
        assert old in text, b
        res = chipbench.run(HERE, [name], which="extra", programs={name: asm.assemble(text.replace(old, new))})
        if res[name]["passed"]:
            let_through.append(b)
    with ThreadPoolExecutor(3) as ex:
        list(ex.map(one, BROKEN))
    assert not let_through


def test_ethernet_program_is_up_to_date():
    sys.path.insert(0, str(HERE / "extra"))
    import ethernet
    assert ethernet.program(extra.ARP) == (HERE / "extra" / "ethernet_tx.s").read_text()


@pytest.mark.parametrize("line,error", [
    ("pin X uo0", "belongs to the host"), ("add r1, r1, 64", "outside"), ("jmp nowhere", "unknown label"),
    ("reg t r3", "is a flag"), ("set NOPE, 1", "not a mapped pin"), ("tick 600", "outside"),
    ("li r1, 2**99999999", "bad number")])
def test_assembler_errors(line, error):
    with pytest.raises(asm.AsmError, match=error):
        asm.assemble(f"lane 0\n{line}\n")


def test_with_foundry_sram():
    names = ["mdio_read", "qspi_read", "uart_duplex"]
    progs = {n: asm.assemble((HERE / "hidden" / f"{n}.s").read_text()) for n in names}
    res = chipbench.run(HERE, names, programs=progs, macro=True)
    assert {n: r["reason"] for n, r in res.items() if not r["passed"]} == {}


def on_lane(name, k):
    text = (HERE / "programs" / f"{name}.s").read_text()
    return asm.assemble(f"host in {k}\nhost out {k}\n" + text.replace("lane 0", f"lane {k}"))


@pytest.mark.parametrize("k", [1, 2, 3])
def test_other_lanes(k):
    names = ["spi_master", "jtag_shift", "i2c_read", "uart_tx"]
    res = chipbench.run(HERE, names, which="visible", programs={n: on_lane(n, k) for n in names})
    assert {n: r["reason"] for n, r in res.items() if not r["passed"]} == {}


EVENTS = """
host in 2
lane 0            ; bit clock for the other lanes
loop: signal 5
  adv 521
  jmp loop
lane 2            ; sends the frame on that clock and hands the stop bit to lane 3
pin TX uio0 od
reg d r1
reg n r2
  set TX, 1
loop: pull d
  await 5         ; clears a tick from before the value came
  await 5
  set TX, 0
  li n, 8
b: await 5
  out TX, d
  djnz n, b
  await 5
  set TX, 1
  signal 1
  await 2
  jmp loop
lane 3            ; shares the released pin and times the stop bit
pin TX uio0 od
  set TX, 1
loop: await 1
  adv 600
  signal 2
  jmp loop
"""


def test_events_and_shared_pin():
    p = asm.assemble(EVENTS)
    r = chipbench.run(HERE, ["uart_tx"], which="visible", programs={"uart_tx": p})["uart_tx"]
    assert r["passed"], r["reason"]


def test_timing_in_the_manual():
    """The checker's clock is half a clock before the chip's, so it sees each delay rounded up."""
    head = "lane 0\npin X ui3\npin Y uo1\nset Y, 1\ntick 100\nl: wait X, 0\n"
    tail = "\nadv 300\nset Y, 1\nwait X, 1\njmp l\n"
    listen = "lane 0\npin X ui3\ntick 100\nwait X, 0\nli r1, 0\n{}\nand r1, r1, 1\npush r1\nadv 500\nhalt\n"
    progs = {"latency5": head + "set Y, 0" + tail, "latency101": head + "adv 100\nset Y, 0" + tail,
             "sample97": listen.format("adv 100\nin r1, X msb")}
    same = dict(progs, latency101=head + "set Y, 0 t" + tail, sample97=listen.format("in r1, X msb t"))
    for ps in (progs, same):
        res = chipbench.run(HERE, list(ps), which="timing", programs={n: asm.assemble(t) for n, t in ps.items()})
        assert {n: r["reason"] for n, r in res.items() if not r["passed"]} == {}
