import shutil
from pathlib import Path

import pytest

from asicgen import contract, harness, score, synth, validate

RTL = Path(__file__).parent / "rtl"
MODULES = ["sync_fifo", "uart_tx"]


@pytest.mark.parametrize("name", MODULES)
def test_known_good_design_scores_full_correctness(name):
    c, model, sc = contract.load(name)
    s = score.score((RTL / f"{name}.sv").read_text(), c, model, sc)
    assert s.lint and s.synth and s.correctness == 1, s.feedback
    assert s.reward > 0.7 and s.area_um2 > 0 and s.delay_ps > 0


def test_a_missing_simulator_is_not_blamed_on_the_design(monkeypatch, tmp_path):
    prlimit = shutil.which("prlimit")
    if prlimit:
        (tmp_path / "prlimit").symlink_to(prlimit)
    monkeypatch.setenv("PATH", str(tmp_path))
    c, model, scenarios = contract.load("sync_fifo")
    with pytest.raises(FileNotFoundError, match="iverilog and vvp"):
        harness.simulate((RTL / "sync_fifo.sv").read_text(), c, model, scenarios)


@pytest.mark.parametrize("name", MODULES)
def test_suite_catches_injected_bugs(name):
    c, model, sc = contract.load(name)
    rate, n, alive = validate.kill_rate((RTL / f"{name}.sv").read_text(), c, model, sc)
    print(name, rate, n, alive)
    assert n >= 15 and rate >= 0.8, alive


def test_untrusted_rtl_is_screened():
    for bad in ('initial $system("x");', '`include "/etc/passwd"', 'initial a = 1;', 'always #5 a = 1;'):
        assert harness.screen(f"module m(); {bad} endmodule"), bad
    assert harness.screen("module m(); // $system in a comment\nendmodule") is None


@pytest.mark.parametrize("start,end", [
    ('wire [15:0] a = "/*";', 'wire [15:0] b = "*/";'), ('wire [15:0] a = "//";', ""), ("wire \\a/* ;", "wire \\b*/ ;"),
    ("wire \\a//b ;", ""), ('wire [31:0] a = "\\"/*";', 'wire [31:0] b = "*/";')])
def test_comment_marks_in_strings_and_names_hide_nothing(start, end):
    hidden = 'initial $writememh("out", q);'
    assert harness.screen(f"module m(); {start} {hidden} {end} endmodule")
    assert harness.screen(f"module m(); {start} {end}\n/* {hidden} */ // {hidden}\nendmodule") is None


def test_latch_and_comb_loop_are_rejected():
    latch = "module m(input a, input b, output reg q); always @* if (a) q = b; endmodule"
    loop = "module m(input a, output q); wire t = ~(t & a); assign q = t; endmodule"
    good = "module m(input a, input b, output q); assign q = a ^ b; endmodule"
    r = synth.synthesize(latch, "m")
    assert not r.ok and "dlatch" in r.log, r.log
    r = synth.synthesize(loop, "m")
    assert not r.ok and "loop" in r.log, r.log
    assert synth.synthesize(good, "m").ok


def test_missing_reset_is_caught():
    c, model, sc = contract.load("uart_tx")
    rtl = (RTL / "uart_tx.sv").read_text().replace("left <= 4'd0;", "", 1)
    assert harness.simulate(rtl, c, model, sc).pass_fraction < 1


def test_suspect_scenarios_and_front():
    S, R = harness.ScenarioResult, harness.SimResult
    bad = [R(True, "", [S("a", True), S("b", False)]) for _ in range(10)]
    assert validate.suspect_scenarios(bad) == ["b"]
    good = [R(True, "", [S("a", True), S("b", True)]) for _ in range(4)]
    assert validate.suspect_scenarios(bad + good) == []
    mk = lambda c, a, d: score.Score(True, True, c, a, d, 0, "")
    assert score.pareto_front([mk(1, 10, 10), mk(1, 11, 11), mk(.5, 5, 10), mk(.5, 12, 12)]) == [0, 2]
    assert score.gate(0, 10) == 0.5 and score.gate(10, 10) == 1


def test_pure_wiring_has_zero_area():
    r = synth.synthesize("module m(input a, output q); assign q = a; endmodule", "m")
    assert r.ok and r.area_um2 == 0


def test_feedback_shows_the_cycle_that_causes_a_failure():
    """The bug the untuned coder made first: a push with a pop miscounts."""
    c, model, sc = contract.load("sync_fifo")
    rtl = """module sync_fifo (input logic clk, input logic rst_n, input logic push, input logic [7:0] wdata,
      input logic pop, output logic [7:0] rdata, output logic full, output logic empty);
      logic [2:0] wp, rp; logic [7:0] mem [0:7]; logic [3:0] n;
      assign empty = n == 0; assign full = n == 8; assign rdata = mem[rp];
      always_ff @(posedge clk) if (!rst_n) begin wp <= 0; rp <= 0; n <= 0; end else begin
        if (push && !full) begin mem[wp] <= wdata; wp <= wp + 1; n <= n + 1; end
        if (pop && !empty) begin rp <= rp + 1; n <= n - 1; end end
    endmodule"""
    s = score.score(rtl, c, model, sc)
    last = [x for x in s.feedback.splitlines() if x.startswith("cycle")][-1]
    assert 0 < s.correctness < 1 and "push=1" in last and "pop=1" in last and "expected" in last, s.feedback


def test_feedback_shows_a_whole_wrong_waveform_and_ranks_near_misses():
    c, model, scenarios = contract.load("uart_tx")
    good = (RTL / "uart_tx.sv").read_text()
    stuck = c.header() + "\n  assign tx = 1'b1; assign busy = 1'b0;\nendmodule\n"
    r = score.score(stuck, c, model, scenarios)
    assert "tx expected: 1 for 2, 0 for" in r.feedback, r.feedback
    assert "tx actual:" in r.feedback and 0 < r.match < 1
    assert score.score(good, c, model, scenarios).match == 1


def test_synthesis_feedback_is_the_error_and_not_the_log():
    c, model, sc = contract.load("uart_tx")
    rtl = c.header() + "\n  always_comb begin if (start) tx = data[0]; busy = 0; end\nendmodule"
    s = score.score(rtl.replace("output wire", "output logic"), c, model, sc)
    line = s.feedback.split("synthesis failed: ")[1]
    assert "atch" in line and "Executing" not in line, s.feedback
