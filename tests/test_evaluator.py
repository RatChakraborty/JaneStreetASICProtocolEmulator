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
