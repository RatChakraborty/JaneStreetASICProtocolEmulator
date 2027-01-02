import pytest

from asicgen import improver
from asicgen.contract import ROOT

LEAF = """`default_nettype none
module leaf (input wire clk, rst_n, input wire s, input wire [7:0] a, b, output logic [7:0] q, output wire [7:0] y);
  wire [7:0] sum = a + b, dif = a - b;
  assign y = s ? sum : dif;
  always_ff @(posedge clk or negedge rst_n) if (!rst_n) q <= 0; else q <= y;
endmodule
`default_nettype wire
"""
TOP = """module tiny (input wire clk, rst_n, input wire s, input wire [7:0] a, b, output wire [7:0] q);
  wire [7:0] y;
  leaf u (.clk(clk), .rst_n(rst_n), .s(s), .a(a), .b(b ^ y0), .q(q), .y(y));
  wire [7:0] y0 = {8{s & a[0]}};
  wire unused = ^y;
endmodule
"""
SHARED = LEAF.replace("wire [7:0] sum = a + b, dif = a - b;", "").replace("s ? sum : dif", "a + (b ^ {8{~s}}) + {7'b0, ~s}")


def test_only_equal_modules_pass():
    def why(new, old=LEAF, name="leaf"):
        assert new != old
        return improver.same(old, new, name, LEAF if name == "tiny" else "")
    assert why(SHARED) is None
    assert why(LEAF.replace("sum", "tmp").replace("dif", "sum")) is None            # a wire may change its name and meaning
    assert "not proven" in why(LEAF.replace("a - b", "a - b - 8'd1"))
    assert "not proven" in why(LEAF.replace("q <= 0", "q <= 1"))
    assert "reset" in why(LEAF.replace(" or negedge rst_n", ""))
    assert "ports changed" in why(LEAF.replace("output wire [7:0] y);", "output wire [7:0] y, output wire z); assign z = s;"))
    assert "compile" in why(LEAF.replace("assign y", "asign y"))
    assert "compile" in why(LEAF.replace("  assign y = s ? sum : dif;\n", ""))      # an output without a driver
    assert why(TOP.replace("s & a[0]", "a[0] & s"), TOP, "tiny") is None
    assert "not proven" in why(TOP.replace("s & a[0]", "s | a[0]"), TOP, "tiny")    # a wrong input of an instance


def test_screen():
    def answer(rtl):
        return improver.screen(f"Shares the adder.\n```verilog\n{rtl}```", "leaf", LEAF)
    assert answer(SHARED)[1] is None
    assert "unchanged" in answer(LEAF.replace("  wire", "  // note\n  wire", 1))[1]
    assert "not allowed" in answer(SHARED.replace("7'b0", "7'bx"))[1]
    assert "not allowed" in answer(SHARED.replace("  assign", "  (* keep *) assign"))[1]
    assert "exactly one" in answer(SHARED + "module b; endmodule\n")[1]
    assert improver.screen("no code", "leaf", LEAF)[0] is None
    for star in ("@*", "@ (*)", "@( * )"):                  # a simulator would miss signals that a function reads on its own
        rtl = answer(SHARED.replace("  always_ff", f"  reg [7:0] z; always {star} z = a;\n  always_ff"))[0]
        assert "always_comb z = a;" in rtl and "always_ff @(posedge clk" in rtl


class Backend:
    def submit_gguf(self, job, repo, revision, files, requests, template, **kw):
        self.requests = requests
        return "kernel"

    def wait(self, ref, job, limit_s):
        def code(rtl, say="Shares the adder."):
            return f"{say}\n```verilog\n{rtl}```"
        return dict(log={}, texts={"leaf/0": [code(SHARED)], "leaf/1": [code(LEAF.replace("a - b", "b - a"), "Swaps the operands.")], "tiny/2": ["Nothing."]})


@pytest.fixture
def run(tmp_path, monkeypatch):
    d = tmp_path / "chip"
    d.mkdir()
    (d / "leaf.sv").write_text(LEAF)
    (d / "top.sv").write_text(TOP)
    (d / "ISA.md").write_text("manual")
    monkeypatch.setattr(improver, "programs_pass", lambda design, modules: {})
    imp = improver.Improver("t", Backend(), tmp_path)
    imp.start(d, samples=5, rounds=2)
    return imp


def test_a_round_keeps_the_proven_improvement(run, tmp_path):
    assert run.step() == "submitted t-r0"
    first = run.backend.requests
    assert len(first) == 5 and {r["id"].split("/")[0] for r in first} == {"leaf", "tiny"}
    assert "assign y = s ? sum : dif;" in next(r for r in first if r["id"].startswith("leaf"))["messages"][1]["content"]
    assert run.step() == "submitted t-r1"
    good, bad, none = run.s["tried"]
    assert good["used"] and run.s["now"]["area"] < run.s["base"]["area"]
    assert "not proven" in bad["why"] and "no complete module" in none["why"]
    told = next(r for r in run.backend.requests if r["id"].startswith("leaf"))["messages"][1]["content"]
    assert "~s" in told and "Swaps the operands." in told and "Shares the adder." in told       # it goes on from the better module
    run.write(tmp_path / "out")
    assert "~s" in (tmp_path / "out" / "leaf.sv").read_text() and (tmp_path / "out" / "ISA.md").exists()


def test_a_rewrite_that_breaks_a_program_is_not_used(run, monkeypatch):
    monkeypatch.setattr(improver, "programs_pass", lambda design, modules: {"uart": "wrong bit"})
    run.step()
    run.step()
    assert run.s["tried"][0]["failed"] and run.s["now"] == run.s["base"]


def test_real_designs_are_read():
    for d in ("four_lane", "generated_c1"):
        m = improver.read(ROOT / "designs" / d)
        assert improver.top_of(m) == "tt_um_protocol_emulator" and len(m) == 4
        assert "Signals along the longest path: " in improver.anatomy("host", m)
