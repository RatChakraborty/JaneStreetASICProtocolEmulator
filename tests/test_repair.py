import json
from pathlib import Path

import pytest

from asicgen import coder, repair_test
from asicgen.train import data, hardware, repair

ROOT = Path(__file__).parent.parent
GOOD = """module cnt(input clk, input rst, input en, output reg [3:0] q, output wrap);
assign wrap = en && q == 4'd9;
always @(posedge clk) begin
  if (rst) begin
    q <= 4'd0;
  end else if (en) begin
    q <= wrap ? 4'd0 : q + 4'd1;
  end
end
endmodule
"""


def row(code=GOOD, **kw):
    return dict(question="Count from 0 to 9 while en is 1.", ground_truth=code, generated_verilog=code, verified="True",
                reasoning_trace="Count up.", **kw)


def test_examples_show_the_bug_and_the_answer_repairs_it():
    xs = repair.examples((dict(row(), name="cnt"), 6, 1))
    assert len(xs) >= 4
    for x in xs:
        assert "test scenarios fail" in x["feedback"] or "error" in x["feedback"]
        prompt, answer = repair.messages(x)
        assert x["bad"].strip() in prompt[2]["content"] and x["good"].strip() not in str(prompt)
        assert repair.fixed(coder.extract(answer, "cnt"), x)
        assert not repair.fixed(x["bad"], x)


def test_a_late_output_is_one_of_the_bugs():
    late = [code for kind, code in repair.bugs(repair.tidy(GOOD)) if kind == "late"]
    assert len(late) == 1 and "wrap_q <= en && q == 4'd9" in late[0]


def test_evaluation_modules_and_protocols_are_left_out():
    rows = [row(GOOD.replace("cnt", n)) for n in ("uart_tx", "my_fifo", "spi_shift", "dht_reader")]
    train, held, dropped = repair.build(rows, 10, 2, workers=1, log=lambda *a, **k: None)
    assert not train and not held and sum(dropped.values()) == 4


def test_the_saved_sets_do_not_overlap():
    train = [json.loads(x) for x in repair.gzip.open(ROOT / "runs/repair-1/train.jsonl.gz", "rt")]
    held = repair_test.load()
    assert len(held) == 60 and not {x["name"] for x in train} & {x["name"] for x in held}
    assert not {x["good"] for x in train} & {x["good"] for x in held}
    assert not any(repair.BANNED.search(x["question"] + x["good"]) for x in train + held)


def test_training_rows_are_encoded_as_the_repair_conversation():
    class Tok:
        def apply_chat_template(self, m, **kw):
            return "".join(x["content"] for x in m)

        def __call__(self, t, **kw):
            return {"input_ids": list(t)}
    x = repair.training_rows(ROOT / "runs/repair-1/train.jsonl.gz")[0]
    e = data.encode(Tok(), x, 10**6)
    learned = "".join(c for c, y in zip(e["input_ids"], e["labels"]) if y != -100)
    assert learned == x["answer"] + "<|im_end|>\n" and x["messages"][-1]["role"] == "user"


def test_the_32b_model_refuses_small_gpus():
    with pytest.raises(RuntimeError, match="A100"):
        hardware.for_32b(hardware.GPUS["L4"])
    g = hardware.for_32b(hardware.GPUS["A100"])
    assert g.quantize and g.batch * g.accumulate == 16
