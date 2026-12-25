from concurrent.futures import ThreadPoolExecutor

import pytest

from asicgen import harness, score, validate
from asicgen.train import repair, tasks


@pytest.mark.parametrize("family", tasks.FAMILIES)
def test_text_model_and_design_agree(family):
    ts = tasks.bank(8, [family])
    assert len(ts) >= 2
    with ThreadPoolExecutor(2) as ex:
        for t, s in zip(ts, ex.map(lambda t: harness.simulate(t.reference, t.contract, t.model, t.scenarios, jobs=1), ts)):
            assert s.compiled and s.pass_fraction == 1, (t.contract.behavior, s.log, score.tool_notes(s))


def test_scenarios_find_bugs():
    """Most small bugs in the correct designs must show, else a wrong answer would pass as training data."""
    jobs = [(t, m) for f in tasks.FAMILIES for t in [tasks.task(f, 1)] for _, m in validate.mutants(t.reference)[:6]]
    with ThreadPoolExecutor(4) as ex:
        bad = list(ex.map(lambda j: harness.simulate(j[1], j[0].contract, j[0].model, j[0].scenarios, jobs=1), jobs))
    caught = sum(not s.compiled or s.pass_fraction < 1 for s in bad)
    assert caught / len(jobs) > 0.85, [j[0].id for j, s in zip(jobs, bad) if s.compiled and s.pass_fraction == 1]


def test_no_evaluation_module():
    for f in tasks.FAMILIES:
        t = tasks.task(f, 0)
        assert not repair.BANNED.search(t.contract.behavior + t.contract.header()), f
    assert not {t.family for t in tasks.bank(2)} & set(tasks.HELD_OUT)
    assert tasks.load("stack-3").contract == tasks.task("stack", 3).contract


def test_practice_sorts_answers_and_exports_only_right_ones(tmp_path, monkeypatch):
    from asicgen.train import practice
    monkeypatch.setattr(practice, "ROOT", tmp_path)
    t, sent = tasks.task("glitch_filter", 0), {}

    def submit(run, model, reqs, **kw):
        sent[run] = reqs
        return "job"
    monkeypatch.setattr(practice.kaggle, "submit", submit)
    good, bad = (f"Reason.\n```systemverilog\n{x}\n```" for x in (t.reference, t.reference.replace("c + 1", "c + 2")))
    monkeypatch.setattr(practice.tasks, "bank", lambda n, f=None: [t])
    practice.start("w", "m", False, 1, 3, None)
    monkeypatch.setattr(practice.kaggle, "wait", lambda *a, **k: dict(texts={t.id: [good, bad, "no code"]}))
    assert practice.step("w").startswith("finished: 1 of 3 answers right, 1 of 1 tasks")
    practice.start("f", "m", False, 1, 1, "w")
    k = f"{t.id}/0"
    assert [r["id"] for r in sent["f"]] == [k] and "c + 2" in sent["f"][0]["messages"][2]["content"]
    monkeypatch.setattr(practice.kaggle, "wait", lambda *a, **kw: dict(texts={k: [good, bad]}))
    practice.step("f")
    assert practice.export("d", ["w", "f"]) == "2 examples"
    rows = list(practice.examples("f"))
    assert len(rows[0]["messages"]) == 4 and rows[0]["answer"].startswith("Reason.") and rows[0]["kind"] == "repair"
    practice.start("h", "m", True, 1, 1, None)
    monkeypatch.setattr(practice.kaggle, "wait", lambda *a, **kw: dict(texts={t.id: [good]}))
    practice.step("h")
    with pytest.raises(ValueError):
        practice.export("d2", ["h"])
