from pathlib import Path

import pytest

from asicgen import coder, contract, kaggle
from asicgen.controller import Run

RTL = Path(__file__).parent / "rtl"
GOOD = (RTL / "uart_tx.sv").read_text()
BAD = GOOD.replace("{data, 1'b0}", "{data, 1'b1}")


def fence(rtl):
    return f"Reasoning.\n```systemverilog\n{rtl}\n```"


class Fake:
    """Backend that answers from a script and records requests."""

    def __init__(self, *rounds):
        self.rounds, self.sent = list(rounds), []

    def submit(self, jid, model, reqs, seed=0, **extra):
        self.sent.append(reqs)
        self.extra = extra
        return "ref"

    def wait(self, ref, jid):
        texts = self.rounds.pop(0)
        return {"texts": {r["id"]: texts for r in self.sent[-1]}, "log": {}}


def test_wrong_design_is_repaired_with_tool_feedback(tmp_path):
    f = Fake([fence(BAD), "no code"], [fence(GOOD)])
    run = Run("t", f, tmp_path)
    run.start(["uart_tx"], "m", samples=2)
    run.step()
    assert run.step().startswith("submitted")
    msg = f.sent[1][0]["messages"][-1]["content"]
    assert "tx expected 0 got 1" in msg
    assert Run("t", f, tmp_path).step() == "finished"  # state survives a restart
    assert Run("t", f, tmp_path).s["modules"]["uart_tx"]["state"] == "PASS"


def test_module_escalates_after_last_round(tmp_path):
    run = Run("t", Fake([fence(BAD)], [fence(BAD)]), tmp_path)
    run.start(["uart_tx"], "m", samples=1, rounds=2)
    run.step()
    run.step()
    assert run.step() == "finished"
    assert run.s["modules"]["uart_tx"]["state"] == "ESCALATE"


def test_prompts_never_contain_the_tests_or_other_designs():
    c = contract.load("uart_tx")[0]
    text = " ".join(m["content"] for m in coder.generate(c))
    assert "scenario" not in text and "lane" not in text


def test_extract_takes_the_last_matching_block():
    t = "```verilog\nmodule a(); endmodule\n```\n```\nmodule b(); endmodule\n```"
    assert coder.extract(t, "a") == "module a(); endmodule"
    assert coder.extract(t, "c") is None


def test_worker_script_is_valid_after_substitution():
    import ast
    import json
    job = json.dumps(dict(requests=[kaggle.request("x", [{"role": "user", "content": 'a\n"q" \\n \' b'}])]))
    src = kaggle.WORKER.read_text().replace("__JOB__", job)
    lit = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Constant) and "requests" in str(n.value))
    assert json.loads(lit.value) == json.loads(job)


@pytest.mark.parametrize("quotes", range(1, 8))
def test_worker_script_carries_any_quotes(quotes):
    """A reference model may hold a docstring in single quotes, and the verifier's repair prompt repeats it."""
    import ast
    import json
    q = "'" * quotes
    job = dict(requests=[kaggle.request("x", [{"role": "user", "content": f"def f():\n    {q}it's \\ a \"doc\"{q}\n"}])])
    src = kaggle._script(kaggle.WORKER, job)
    lit = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Constant) and "requests" in str(n.value))
    assert json.loads(lit.value) == job


def test_tuned_run_uses_the_adapter_and_its_training_prompt(tmp_path):
    from asicgen.train import data
    f, a = Fake([fence(BAD)], [fence(GOOD)]), {"url": "https://x", "sha256": {}}
    run = Run("t", f, tmp_path)
    run.start(["uart_tx"], "m", samples=1, adapter=a)
    run.step()
    assert f.extra["adapter"] == a and f.extra["kernel"] != kaggle.KERNEL
    want = data.contract_prompt(contract.load("uart_tx")[0])
    assert f.sent[0][0]["messages"] == want and f.sent[0][0]["max_tokens"] == 8000
    run.step()
    assert f.sent[1][0]["messages"][:2] == want and "tx expected 0" in f.sent[1][0]["messages"][-1]["content"]


def test_a_working_design_with_one_synthesis_error_is_repaired_first(tmp_path):
    r = Run("s", None, tmp_path)
    r.start(["sync_fifo"], "m")
    r.s["round"] = 1
    a = dict(id="a", rtl="x", synth=True, correctness=0.1, match=0.9, reward=0.25, area_um2=9, feedback="f")
    b = dict(id="b", rtl="y", synth=False, correctness=0.85, match=0.99, reward=0.1, area_um2=0, feedback="latch")
    assert [c["id"] for c in r.select([a, b])][0] == "b"
