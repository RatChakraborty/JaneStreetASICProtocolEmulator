import json

from asicgen.architect import HELD_OUT
from asicgen.gen import designer
from asicgen.tio.corpus import PROGRAMS


class Fake:
    def __init__(self):
        self.sent = []

    def submit_gguf(self, jid, repo, rev, files, reqs, template, **kw):
        self.sent.append(reqs)
        return "ref"

    def wait(self, ref, jid, **kw):
        return dict(log={}, texts=dict(new=['```json\n{"lanes": 2}\n```', '```json\n{"lanes": 9}\n```', "none"]))


def test_rounds_feed_measurements_back_and_hide_the_held_out(tmp_path, monkeypatch):
    def measure(d, workers):
        t = designer.table.Table(d)
        return dict(ok=True, lane_um2=40000, logic_ps=5000, passed=15, of=15, failed={}, total_words=10 * len(PROGRAMS),
                    words=dict.fromkeys(PROGRAMS, 10 * t.lanes), log="")
    monkeypatch.setattr(designer.measure, "measure", measure)
    f = Fake()
    d = designer.Designer("d", f, tmp_path)
    d.start(samples=4, rounds=2)
    d.step()
    d.step()
    assert [c["ok"] for c in d.s["pool"]] == [True, False, False]
    text = json.dumps(f.sent)
    assert "whole chip about" in text and "lanes must be 1 to 4" in text
    assert not any(n in text for n, p in PROGRAMS.items() if p["family"] in HELD_OUT)
    assert d.step() == "finished" and d.s["chosen"] == "t0"


def test_deeper_queues_cost_area(monkeypatch):
    monkeypatch.setattr(designer.measure, "measure", lambda d, workers: dict(
        ok=True, lane_um2=40000, logic_ps=5000, passed=15, of=15, failed={}, total_words=150, words=dict.fromkeys(PROGRAMS, 10), log=""))
    small, deep = (designer.grade(dict(lanes=4, fifo=n)) for n in (4, 8))
    more = 2 * (designer.QUEUE_UM2[8] - designer.QUEUE_UM2[4])
    assert deep["cost"] - small["cost"] == more == deep["held_out_cost"] - small["held_out_cost"]
    assert "for its queues" in deep["feedback"]
