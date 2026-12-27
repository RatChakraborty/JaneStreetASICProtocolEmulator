import json

import pytest

from asicgen import improver, system
from asicgen.contract import ROOT
from asicgen.gen.designer import Designer

GOOD = {"timing__setup__ws": 1.0, "timing__hold__ws": 0.1, "design__instance__area__stdcell": 300000.0, "route__drc_errors": 0.0,
        "design__lvs_error__count": 0.0, "antenna__violating__nets": 0.0}
PASS = dict(gds="success", precheck="success", gates="success")


class Layouts:
    def __init__(self, results):
        self.results, self.ready, self.sent = results, False, []

    def pushed(self, design):
        return self.ready

    def submit(self, design):
        self.sent.append(design)
        return "now"

    def result(self, design, since):
        return self.results["improved" if design.endswith("_improved") else "plain"]


def result(checks=PASS, **changes):
    return dict(run=1, metrics={**GOOD, **changes}, checks=checks)


@pytest.fixture
def make(tmp_path, monkeypatch):
    """A run whose design agent is finished and whose improver changes one module."""
    monkeypatch.setattr(Designer, "step", lambda self: "finished")
    monkeypatch.setattr(improver, "programs_pass", lambda design, modules: {})
    monkeypatch.setattr(improver, "chip", lambda modules: dict(ok=True, area=100, delay=100, log=""))

    def step(self):
        self.s["modules"]["fifo"] = self.s["modules"]["fifo"] + "// better\n"
        self.save()
        return "finished: x"
    monkeypatch.setattr(improver.Improver, "step", step)

    def run(plain, improved):
        table = json.loads((ROOT / "designs" / "generated_c1" / "table.json").read_text())
        (tmp_path / "d").mkdir()
        (tmp_path / "d" / "designer.json").write_text(json.dumps(dict(pool=[
            dict(id="t0", ok=False, cost=1e9), dict(id="t1", ok=True, cost=5, held_out_cost=9, table=table), dict(id="t2", ok=True, cost=6, held_out_cost=1, table=table)])))

        def design(d, out):
            out.mkdir()
            (out / "table.json").write_text(json.dumps(d))
            (out / "layout.json").write_text('{"clock_ns": 15.0}')
            for f in (ROOT / "designs" / "generated_c1").glob("*.sv"):
                (out / f.name).write_text(f.read_text())
        monkeypatch.setattr(system.generator, "design", design)
        s = system.System("s", tmp_path, str(tmp_path / "designs"), Layouts(dict(plain=plain, improved=improved)))
        (tmp_path / "designs").mkdir()
        s.start("d")
        return s
    return run


def test_from_table_to_chosen_chip(make):
    s = make(result(), result(design__instance__area__stdcell=290000.0))
    assert s.step().startswith("waiting: commit and push")
    assert [c["table"] for c in s.s["chips"]] == ["t2"]                  # held-out programs count in the choice
    assert not s.layouts.sent
    s.layouts.ready = True
    assert s.step().startswith("finished: stage DONE")
    assert len(s.layouts.sent) == 2 and s.s["chosen"].endswith("s_t2_improved")
    assert "// better" in (ROOT / s.s["chosen"] / "fifo.sv").read_text()


@pytest.mark.parametrize("improved", [result(dict(PASS, gates="failure")), result(route__drc_errors=2.0), result(timing__setup__ws=-3.0),
                                      result(design__instance__area__stdcell=310000.0), result(dict(gds="success"))])
def test_falls_back_to_the_generated_chip(make, improved):
    s = make(result(), improved)
    s.layouts.ready = True
    assert s.step().startswith("finished: stage DONE") and s.s["chosen"].endswith("s_t2")


def test_reports_when_nothing_passes(make):
    s = make(dict(run=1, metrics={}, checks=dict(gds="failure")), None)
    s.layouts.ready = True
    assert s.step().startswith("waiting: layout")
    s.layouts.results["improved"] = result(dict(PASS, precheck="failure"))
    said = s.step()
    assert "stage FAILED" in said and "no timing" in said and "precheck: failure" in said
