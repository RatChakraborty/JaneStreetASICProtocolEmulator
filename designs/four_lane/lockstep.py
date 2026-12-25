"""Random programs run in lockstep on the RTL and the Python model: python lockstep.py [PROGRAMS] [SEED]"""
import random
import subprocess
import sys
import tempfile
from pathlib import Path

from model import Lane

HERE = Path(__file__).resolve().parent
CLOCKS = 400
FIELDS = ["run", "late", "pc", "el", "tick", "par", "flag", *(f"r{i}" for i in range(8)), *(f"map{i}" for i in range(8)),
          "od", "val", "drv", "bus_base", "bus_val", "bus_drv", "pop", "push", "fout", "set", "clear"]
TB = """`timescale 1ns/1ps
module tb;
  reg clk = 0, rst_n = 1, start = 0;
  reg [15:0] prog [0:255];
  reg [50:0] stim [0:%(n)d];
  reg [15:0] el0 [0:0]; reg [15:0] ins; reg [50:0] s; integer i;
  wire run, late, men, fpop, fpush, bdrv; wire [7:0] ma, val, drv, bval, es, ec; wire [39:0] map; wire [4:0] bb;
  wire [15:0] fo;
  lane dut (.clk(clk), .rst_n(rst_n), .start(start), .stop(1'b0), .entry(8'd0), .run(run), .late(late), .mem_en(men),
            .mem_addr(ma), .ins(ins), .pins(s[23:0]), .map(map), .val(val), .drv(drv), .bus_base(bb), .bus_val(bval),
            .bus_drv(bdrv), .fin(s[39:24]), .fin_ok(s[40]), .fout_ok(s[41]), .fin_pop(fpop), .fout_push(fpush),
            .fout(fo), .events(s[49:42]), .ev_set(es), .ev_clr(ec));
  initial begin
    $readmemh("prog.hex", prog); $readmemh("stim.hex", stim); $readmemh("el.hex", el0); s = 0; ins = 0;
    #1 rst_n = 0; #4 rst_n = 1; start = 1; #5 clk = 1; ins = prog[0]; #1 dut.el = el0[0]; #4 clk = 0; start = 0;
    for (i = 0; i < %(n)d; i = i + 1) begin
      s = stim[i]; #4;
      $write("%%0d %%0d %%0d %%0d %%0d %%0d %%0d", run, late, dut.pc, dut.el, dut.tick, dut.par, dut.flag);
      $write(" %%0d %%0d %%0d %%0d %%0d %%0d %%0d %%0d", dut.r[0], dut.r[1], dut.r[2], dut.r[3], dut.r[4], dut.r[5], dut.r[6], dut.r[7]);
      $write(" %%0d %%0d %%0d %%0d %%0d %%0d %%0d %%0d", map[4:0], map[9:5], map[14:10], map[19:15], map[24:20], map[29:25], map[34:30], map[39:35]);
      $display(" %%0d %%0d %%0d %%0d %%0d %%0d %%0d %%0d %%0d %%0d %%0d", dut.od, val, drv, bb, bval, bdrv, fpop, fpush, fpush ? fo : 16'd0, es, ec);
      #1 clk = 1; if (men) ins <= prog[ma]; #5 clk = 0;
    end
    $finish;
  end
endmodule
"""


def word(rng):
    """Mostly useful instructions, some of them any bit pattern, with short waits so that programs move on."""
    k = rng.random()
    w = rng.getrandbits(16)
    if k < 0.06:
        return 3 << 13 | rng.randrange(12)                                # short adv
    if k < 0.10:
        return 3 << 13 | 1 << 12 | 1 << 9 | rng.randrange(9)              # short tick
    if k < 0.14:
        return 6 << 13 | rng.randrange(8) << 10 | rng.randrange(24)       # small constant
    if w >> 13 == 3 and (not w >> 12 & 1 or w >> 9 & 15 in (8, 9, 10) or w >> 6 & 127 == 0b1011100):
        return rng.randrange(6) << 13 | rng.getrandbits(13) if rng.random() < 0.9 else w
    return w


def trial(vvp, rng, work):
    prog = [word(rng) for _ in range(256)]
    pins, stim = rng.getrandbits(24), []
    for _ in range(CLOCKS + 1):
        if rng.random() < 0.3:
            pins ^= 1 << rng.randrange(24)
        if rng.random() < 0.1:
            pins = rng.getrandbits(24)
        ev = rng.getrandbits(8) & rng.getrandbits(8)
        stim.append(pins | rng.getrandbits(16) << 24 | (rng.random() < 0.6) << 40 | (rng.random() < 0.6) << 41 | ev << 42)
    (work / "prog.hex").write_text("\n".join(f"{x:04x}" for x in prog))
    (work / "stim.hex").write_text("\n".join(f"{x:013x}" for x in stim))
    el = rng.choice([0, 0, 0, 65300 + rng.randrange(230)])  # the counter near its limit, which 400 clocks cannot reach
    (work / "el.hex").write_text(f"{el:x}")
    out = subprocess.run(["vvp", "-n", str(vvp)], cwd=work, capture_output=True, text=True, timeout=60).stdout
    rows = [ln.split() for ln in out.splitlines() if ln[:1].isdigit()]
    m, used = Lane(), set()
    m.start(0)
    m.el = el
    for i in range(CLOCKS):
        s, w = stim[i], prog[m.pc]
        before = m.state()
        fx = m.step(w, s & 0xFFFFFF, s >> 24 & 0xFFFF, s >> 40 & 1, s >> 41 & 1, s >> 42 & 255)
        want = [*before, fx.get("pop", 0), int("push" in fx), fx.get("push", 0), fx.get("set", 0), fx.get("clear", 0)]
        if before[0]:
            used.add(w >> 13 << 4 | (w >> 9 & 15))
        got = [int(x) if x.isdigit() else x for x in rows[i]] if i < len(rows) else ["end"]
        if got != want:
            bad = [f"{n}: model {a}, rtl {b}" for n, a, b in zip(FIELDS, want, got) if a != b]
            return f"clock {i}, address {before[2]}, previous words {[f'{x:04x}' for x in prog[max(0, before[2] - 2):before[2] + 1]]}: " + "; ".join(bad), used
    return None, used


def main(count=200, seed=0, rtl=HERE / "lane.sv"):
    used = set()
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        (work / "tb.v").write_text(TB % dict(n=CLOCKS))
        subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(work / "s.vvp"), str(rtl), str(work / "tb.v")],
                       check=True, stderr=subprocess.DEVNULL)  # Icarus prints notes about its always_comb support
        for k in range(count):
            bad, u = trial(work / "s.vvp", random.Random(seed * 1_000_003 + k), work)
            used |= u
            if bad:
                return f"program {k}: {bad}", len(used)
    return None, len(used)


if __name__ == "__main__":
    error, kinds = main(*(int(x) for x in sys.argv[1:3]))
    print(error or f"no difference, {kinds} of 128 instruction forms used")
    sys.exit(bool(error))
