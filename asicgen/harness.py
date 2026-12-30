"""Cycle-accurate comparison of RTL against a Python reference model.

Inputs change on the falling clock edge. Outputs are sampled just before the next rising
edge and again just after it, so a design clocked on the wrong edge fails. rst_n is an ordinary scenario input, so reset behavior is tested too.
Every scenario runs in a fresh simulation, so uninitialized state shows up as X.
"""
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

# Generated RTL is untrusted. No system tasks (file access) and no compiler directives
# other than default_nettype, since `include could read files.
ALLOWED_DOLLAR = {"$clog2", "$signed", "$unsigned", "$bits"}
ALLOWED_TICK = {"`default_nettype"}
MAX_RTL_BYTES = 200_000
# Some broken designs make the compiler or simulator use all memory. macOS has no such limit.
CAP = [] if sys.platform == "darwin" else ["prlimit", "--as=2000000000"]


@dataclass
class ScenarioResult:
    name: str
    passed: bool
    cycle: int = -1
    signal: str = ""
    expected: str = ""
    actual: str = ""
    trace: str = ""  # the cycles leading up to the failure
    history: str = ""  # wrong outputs over the whole scenario, expected against actual
    match: float = 0.0  # share of output samples that are right, 1 if passed


@dataclass
class SimResult:
    compiled: bool
    log: str = ""
    scenarios: list = field(default_factory=list)

    @property
    def pass_fraction(self):
        return sum(s.passed for s in self.scenarios) / len(self.scenarios) if self.scenarios else 0.0


# Strings and escaped names come first, because a // or /* inside one starts no comment.
COMMENT = re.compile(r'("(?:\\.|[^"\\\n])*"|\\\S+)|//[^\n]*|/\*.*?\*/', re.S)


def strip_comments(rtl):
    return COMMENT.sub(lambda m: m[1] or " ", rtl)


def screen(rtl):
    """Return a reason to reject the source, or None."""
    if len(rtl) > MAX_RTL_BYTES:
        return "source too large"
    code = strip_comments(rtl)
    bad = sorted(set(re.findall(r"\$\w+", code)) - ALLOWED_DOLLAR)
    if bad:
        return f"system tasks not allowed: {', '.join(bad)}"
    bad = sorted(set(re.findall(r"`\w+", code)) - ALLOWED_TICK)
    if bad:
        return f"directives not allowed: {', '.join(bad)}"
    if re.search(r"\binitial\b", code):
        return "initial blocks not allowed: use rst_n"
    if re.search(r"#\s*[\d.]", code):
        return "delays not allowed"
    return None


def _testbench(c):
    ins, outs = c.inputs, c.outputs
    iw, ow = sum(p.width for p in ins), sum(p.width for p in outs)
    decl = [f"  wire [{p.width - 1}:0] {p.name};" for p in ins + outs]
    conn = ", ".join(f".{p.name}({p.name})" for p in ins + outs)
    return f"""`timescale 1ns/1ps
module asicgen_tb;
  reg clk = 0;
  reg [{iw - 1}:0] vec, mem [0:65535];
{chr(10).join(decl)}
  assign {{{", ".join(p.name for p in ins)}}} = vec;
  wire [{ow - 1}:0] res = {{{", ".join(p.name for p in outs)}}};
  {c.name} dut (.clk(clk), {conn});
  integer i, n;
  reg [8*512-1:0] path;
  initial begin
    if (!$value$plusargs("n=%d", n)) $finish;
    if (!$value$plusargs("vec=%s", path)) $finish;
    $readmemb(path, mem, 0, n-1);
    for (i = 0; i < n; i = i + 1) begin
      vec = mem[i]; #5; $display("R%b", res);
      clk = 1; #2; $display("R%b", res); #3; clk = 0;
    end
    $finish;
  end
endmodule
"""


def expected(contract, model_cls, vectors):
    """Expected outputs before and after each rising edge. None means don't care."""
    if hasattr(model_cls, "rows_for"):  # a frozen suite holds recorded outputs
        return model_cls.rows_for(vectors)
    m, rows = model_cls(), []
    for v in vectors:
        rows.append(m.outputs(v))
        m.step(v)
        rows.append(m.outputs(v))
    return rows


def _trace(contract, vectors, want, rows, cyc, before=5):
    """Inputs of each cycle with the outputs right after its rising edge."""
    def fields(row):
        pos, out = 0, {}
        for p in contract.outputs:
            out[p.name] = row[pos:pos + p.width]
            pos += p.width
        return out
    lines = []
    for c in range(max(0, cyc - before), cyc + 1):
        ins = " ".join(f"{p.name}={vectors[c][p.name]:0{p.width}b}" for p in contract.inputs)
        got = fields(rows[2 * c + 1]) if 2 * c + 1 < len(rows) else {}
        outs = " ".join(f"{n}={v}" + ("" if (e := want[2 * c + 1][n]) is None or
                                      format(e, f"0{len(v)}b") == v else f"(expected {e:0{len(v)}b})")
                        for n, v in got.items())
        lines.append(f"cycle {c}: {ins} | after edge: {outs}")
    return "\n".join(lines)


def _runs(values, limit=24):
    """0,0,0,1 becomes "0 for 3, 1 for 1"."""
    out = []
    for v in values:
        if out and out[-1][0] == v:
            out[-1][1] += 1
        else:
            out.append([v, 1])
    return " ".join(f"{v} for {n}," for v, n in out[:limit]).rstrip(",") + (" ..." if len(out) > limit else "")


def _history(contract, want, rows):
    """(text, share of right samples) over a scenario, from the outputs right after each edge."""
    right = total = pos = 0
    lines = []
    for p in contract.outputs:
        got = [r[pos:pos + p.width] for r in rows[1:len(want):2]]
        pos += p.width
        exp = [None if w[p.name] is None else format(w[p.name], f"0{p.width}b") for w in want[1::2]]
        ok = [e is None or e == g for e, g in zip(exp, got)]
        right, total = right + sum(ok), total + len(exp)
        if not all(ok):
            lines += [f"{p.name} expected: {_runs(g if e is None else e for e, g in zip(exp, got))}",
                      f"{p.name} actual:   {_runs(got)}"]
    return "\n".join(lines), right / total if total else 0.0


def _run_one(contract, vvp, work, idx, name, vectors, model_cls, timeout):
    vec = work / f"v{idx}.txt"
    vec.write_text("\n".join(
        "".join(format(v[p.name], f"0{p.width}b") for p in contract.inputs) for v in vectors) + "\n")
    try:
        out = subprocess.run([*CAP, "vvp", "-n", str(vvp), f"+n={len(vectors)}", f"+vec={vec}"],
                             capture_output=True, text=True, timeout=timeout).stdout
    except subprocess.TimeoutExpired:
        return ScenarioResult(name, False, 0, "", "", "simulation timeout")
    rows = re.findall(r"^R([01xzXZ]+)$", out, re.M)
    wants = expected(contract, model_cls, vectors)
    for k, want in enumerate(wants):
        cyc = k // 2
        if k >= len(rows):
            return ScenarioResult(name, False, cyc, "", "", "simulation ended early")
        pos = 0
        for p in contract.outputs:
            got = rows[k][pos:pos + p.width]
            pos += p.width
            if want[p.name] is None:
                continue
            exp = format(want[p.name], f"0{p.width}b")
            if got != exp:
                return ScenarioResult(name, False, cyc, p.name, exp, got,
                                      _trace(contract, vectors, wants, rows, cyc), *_history(contract, wants, rows))
    return ScenarioResult(name, True, match=1.0)


def _need_tools():
    """Without this, prlimit reports a missing compiler in the same way as a design that does not compile."""
    missing = [p for p in (*CAP[:1], "iverilog", "vvp") if not shutil.which(p)]
    if missing:
        raise FileNotFoundError(f"{' and '.join(missing)} not found. The evaluator needs Icarus Verilog"
                                + (" and prlimit from util-linux" if CAP else ""))


def simulate(rtl, contract, model_cls, scenarios, timeout=10, jobs=4):
    _need_tools()
    reason = screen(rtl)
    if reason:
        return SimResult(False, reason)
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        (work / "dut.sv").write_text(rtl)
        (work / "tb.sv").write_text(_testbench(contract))
        try:
            r = subprocess.run([*CAP, "iverilog", "-g2012", "-s", "asicgen_tb", "-o", str(work / "s.vvp"),
                                str(work / "dut.sv"), str(work / "tb.sv")],
                               capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return SimResult(False, "compile timeout")
        if r.returncode:
            return SimResult(False, r.stderr.replace(str(work) + "/", "")[-4000:] or "the compiler crashed on this design")
        with ThreadPoolExecutor(jobs) as ex:
            res = list(ex.map(lambda t: _run_one(contract, work / "s.vvp", work, t[0], t[1][0],
                                                 t[1][1], model_cls, timeout),
                              enumerate(scenarios.items())))
    return SimResult(True, r.stderr, res)
