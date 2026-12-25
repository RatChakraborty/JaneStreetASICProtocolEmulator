import json
from pathlib import Path

import pytest

from asicgen import contract, controller, sandbox, suite, verifier
from asicgen.verifier import Verifier

ROOT = Path(__file__).parent.parent
GOLDEN = {n: (ROOT / "tests/rtl" / f"{n}.sv").read_text() for n in ("sync_fifo", "uart_tx")}
FIFO = (ROOT / "contracts/sync_fifo/model.py").read_text()
SPEC = json.loads((ROOT / "contracts/sync_fifo/contract.json").read_text())
# A plausible misreading: a push into a full FIFO is taken when pop is high.
WRONG = FIFO.replace('push, pop = i["push"] and len(self.q) < 8,', 'push, pop = i["push"] and (len(self.q) < 8 or i["pop"]),')
CONSTANT = """class Model:
    def outputs(self, i): return {"rdata": None, "full": None, "empty": None}
    def step(self, i): pass
"""
assert WRONG != FIFO


def py(src):
    return f"Reasoning.\n```python\n{src}\n```"


@pytest.mark.parametrize("body", [
    "import os", "from random import _os", "import random as r", "x = open('/etc/passwd')", "x = ().__class__",
    "x = '{0.a}'.format(1)", "x = (y for y in []).gi_frame", "def f():\n    yield 1", "try:\n    pass\nexcept: pass",
    "x = getattr(1, 'a')", "x = __builtins__", "from collections import deque as d", "x = random._os"])
def test_unsafe_python_never_runs_usefully(body):
    src = f"{body}\nclass Model:\n    def outputs(self, i): return {{}}\n    def step(self, i): pass\n"
    c = contract.load("sync_fifo")[0]
    try:
        clean = sandbox.screen(src)
    except sandbox.ModelError:
        return
    assert "error" in sandbox.run([clean], c, {"a": [{"rst_n": 1, "push": 0, "wdata": 0, "pop": 0}]})[0]


def test_child_cannot_open_files_even_without_the_screen():
    c = contract.load("sync_fifo")[0]
    src = """
B = ().__class__.__base__
L = [k for k in B.__subclasses__() if k.__name__ == 'BuiltinImporter'][0]
L.load_module('_io').open('/etc/hostname')
"""
    assert "Too many open files" in sandbox.run([src], c)[0]["error"]


def test_a_hanging_or_greedy_model_only_costs_itself():
    c = contract.load("sync_fifo")[0]
    out = sandbox.run([sandbox.screen("x = 0\nwhile True:\n    x = 1\nclass Model: pass"),
                       sandbox.screen("x = [0] * (1 << 40)\nclass Model: pass"), sandbox.screen(FIFO)],
                      c, plan=True, seconds=1.0)
    assert "error" in out[0] and "error" in out[1] and len(out[2]["scenarios"]) == 11


@pytest.mark.parametrize("name,stable", [("sync_fifo", []), ("uart_tx", ["divisor"])])
def test_standard_inputs_alone_match_the_handwritten_tests(name, stable, tmp_path):
    c, model, scen = contract.load(name)
    src = sandbox.screen((ROOT / "contracts" / name / "model.py").read_text())
    s = suite.standard(c, stable)
    [t] = sandbox.run([src], c, s)
    rate, _, _ = suite.strength(c, src, s, t)
    assert rate >= verifier.MIN_STRENGTH
    suite.Suite(c, s, t, src).save(tmp_path / "s.json")
    r = verifier.calibrate(tmp_path / "s.json", (c, model, scen), GOLDEN[name])
    assert r["model_matches_trusted"] and r["good_rtl_passes"] and r["rtl_kill_rate"] >= 0.85


def test_weak_tests_are_noticed():
    c = contract.load("sync_fifo")[0]
    src = sandbox.screen(FIFO)
    s = {"idle": suite.standard(c)["std_idle"]}
    [t] = sandbox.run([src], c, s)
    rate, alive, _ = suite.strength(c, src, s, t)
    assert rate < verifier.MIN_STRENGTH and alive


class Fake:
    def __init__(self, *replies):
        self.replies, self.sent = list(replies), []

    def submit(self, jid, model, reqs, **kw):
        self.sent.append(reqs)
        return "ref"

    def wait(self, ref, jid):
        return {"texts": self.replies.pop(0), "log": {}}


def run(tmp_path, *replies, rounds=2):
    f = Fake(*replies)
    v = Verifier("v", f, tmp_path)
    v.start([SPEC], samples=6, rounds=rounds)
    for _ in range(len(replies) + 1):
        out = v.step()
    return v, f, out


def test_majority_model_becomes_the_suite_and_grades_rtl(tmp_path):
    v, f, out = run(tmp_path, {"sync_fifo/new": [py(FIFO)] * 4 + [py(WRONG), py(CONSTANT), py("import os"), "none"]})
    m = v.s["modules"]["sync_fifo"]
    assert out == "finished" and m["state"] == "READY", m["history"]
    assert m["history"][0]["groups"] == [4, 1]
    run_ = controller.Run("c", Fake({"sync_fifo/new": [f"```systemverilog\n{GOLDEN['sync_fifo']}\n```"]}), tmp_path)
    run_.start(["sync_fifo"], "m", samples=1, rounds=1, suites="v")
    run_.step()
    run_.step()
    assert run_.s["modules"]["sync_fifo"]["pool"][0]["correctness"] == 1
    r = verifier.check(v.suite_path("sync_fifo"), [GOLDEN["sync_fifo"]] * 2)
    assert r["passing"] == 2 and r["suspect"] == [] and r["rtl_kill_rate"] == 1


def test_split_opinions_are_shown_the_exact_dispute_then_flagged(tmp_path):
    split = {"sync_fifo/new": [py(FIFO)] * 3 + [py(WRONG)] * 3}
    v, f, _ = run(tmp_path, split, {"sync_fifo/new": [py(FIFO), py(WRONG)]})
    texts = [r["messages"][-1]["content"] for r in f.sent[1] if not r["id"].endswith("/new")]
    assert len(texts) == 2 and all("push=1" in t and "pop=1" in t and "Either one can be wrong" in t for t in texts)
    m = v.s["modules"]["sync_fifo"]
    assert "can be read two ways" in m["question"]
    # The one disputed sample is asked about on its own. Without a clear answer nothing is accepted.
    [ask] = f.sent[2]
    text = ask["messages"][-1]["content"]
    assert m["state"] == "ASK" and "Engineers disagree between" in text and "class Model" not in text
    assert "3" not in text.split("Engineers disagree")[1].split(".")[0]
    f.replies = [{ask["id"]: ["ANSWER: None"] * 9}]
    assert v.step() == "finished" and m["state"] == "AMBIGUOUS"
    assert not v.suite_path("sync_fifo").exists()


def test_corrections_share_one_vote(tmp_path):
    v, _, _ = run(tmp_path, {"sync_fifo/new": [py(FIFO)] * 2 + [py(WRONG)] * 2},
                  {"sync_fifo/m0": [py(FIFO)] * 6}, rounds=3)
    assert v.s["modules"]["sync_fifo"]["history"][1]["groups"] == [2, 2]


def test_prompts_hold_the_contract_and_no_rtl():
    text = json.dumps(verifier.generate(contract.load("sync_fifo")[0]))
    assert SPEC["behavior"][:60] in text
    assert "always_ff" not in text and "module sync_fifo (" not in text


def test_the_largest_of_many_small_groups_is_not_accepted(tmp_path):
    odd = [py(FIFO.replace("== 8", f"== {k}").replace("< 8", f"< {k}")) for k in (3, 4, 5, 6)]
    v, _, _ = run(tmp_path, {"sync_fifo/new": [py(FIFO)] * 3 + odd}, rounds=1)
    m = v.s["modules"]["sync_fifo"]
    assert m["history"][0]["groups"] == [3, 1, 1, 1, 1] and m["state"] == "ASK", m["history"]


def test_answers_to_single_questions_find_the_right_model(tmp_path):
    """The right model is in the minority, and the answers come from the trusted model."""
    from asicgen import harness
    wrong = [py(FIFO.replace("== 8", f"== {k}").replace("< 8", f"< {k}")) for k in (4, 4, 4, 5)]
    v, f, _ = run(tmp_path, {"sync_fifo/new": [py(FIFO)] * 2 + wrong}, rounds=1)
    m = v.s["modules"]["sync_fifo"]
    assert m["state"] == "ASK"
    c, model, _ = contract.load("sync_fifo")
    scen = suite.standard(c)
    f.replies = [{f"sync_fifo/ask/{q}": [f"work\nANSWER: {right}"] * 7 + ["ANSWER: 0", "?"] for q, d in m["asked"].items()
                  if d["sequence"] in scen for right in
                  [harness.expected(c, model, scen[d["sequence"]])[2 * d["cycle"] + d["after"]][d["port"]]]}]
    assert v.step() == "finished" and m["state"] == "READY", m["history"]
    r = verifier.calibrate(v.suite_path("sync_fifo"), contract.load("sync_fifo"), GOLDEN["sync_fifo"])
    assert r["model_matches_trusted"]
