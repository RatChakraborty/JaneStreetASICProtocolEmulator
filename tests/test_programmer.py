import json
from pathlib import Path

import pytest

from asicgen import programmer as pg
from asicgen.contract import ROOT

DESIGN = ROOT / "designs" / "four_lane"
GOOD = (DESIGN / "hidden" / "uart_duplex.s").read_text()


class Fake:
    """Returns scripted replies and records the prompts."""

    def __init__(self, *rounds):
        self.rounds, self.sent = list(rounds), []

    def submit(self, jid, model, reqs, **kw):
        self.sent.append(reqs)
        return "ref"

    def wait(self, ref, jid):
        reply = self.rounds.pop(0)
        return dict(job=jid, log={}, texts={r["id"]: [reply] * r["n"] for r in self.sent[-1]})


def test_repairs_until_solved(tmp_path):
    bad = GOOD.replace("set TX, par t", "set TX, 0 t")
    b = Fake("no code here", f"```asm\n{bad}```", f"Fixed.\n```asm\n{GOOD}```")
    p = pg.Programmer("t", b, tmp_path)
    p.start(DESIGN, samples=4, rounds=4, tasks=["uart_duplex"])
    p.step()
    prompt = b.sent[0][0]["messages"][-1]["content"]
    assert "Four-lane protocol processor" in prompt and "1 Mbit/s" in prompt
    for other in ("PS/2", "Wiegand", "expect"):
        assert other not in prompt
    p.step()
    assert not p.select("uart_duplex")
    p.step()
    c = p.select("uart_duplex")[0]
    assert c["ran"] and "parity" in c["feedback"] and c["clocks"] > 600
    assert "parity" in b.sent[2][-1]["messages"][-1]["content"]
    assert p.step() == "finished" and p.solved("uart_duplex")["round"] == 2
    assert json.loads(p.path.read_text())["round"] == 3


def test_feedback_from_the_assembler():
    with pytest.raises(ValueError, match="line 2.*unknown instruction 'mov2'"):
        pg.assemble(DESIGN, "lane 0\nmov2 r1, r2\n")


def test_design_is_frozen(tmp_path, monkeypatch):
    p = pg.Programmer("t", Fake(), tmp_path)
    p.start(DESIGN, tasks=["uart_duplex"])
    monkeypatch.setattr(pg.Programmer, "digest", staticmethod(lambda d: "other"))
    with pytest.raises(RuntimeError, match="changed"):
        p.step()


def test_document_example_works():
    """The one program in the manual, checked with the visible UART task."""
    from asicgen.bench import chipbench
    src = pg.extract((DESIGN / "ISA.md").read_text())
    r = chipbench.run(DESIGN, ["uart_tx"], which="visible", programs={"uart_tx": pg.assemble(DESIGN, src)})
    assert r["uart_tx"]["passed"], r
