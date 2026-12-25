"""Training examples from VeriThoughts (MIT licence), whose answers were written by
DeepSeek-R1 and checked for formal equivalence with the original design."""
import json
import random
import re

from .. import harness

REPO, REVISION = "wilyub/VeriThoughtsTrainSet", "c9953c278126e7450d253decc49cf76abccd5fd5"
FILE = "hf_complete_trainset.jsonl"
SYSTEM = ("You are an RTL engineer. You write synthesizable SystemVerilog for a 130 nm ASIC. Reason step by step "
          "about the state, the exact clock cycles and the edge cases. Then answer with one ```systemverilog "
          "code block that holds the whole module.")
EVAL_NAMES = {"sync_fifo", "uart_tx"}  # modules the evaluation asks for, so never trained on


def prompt(question):
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": question.strip()}]


def contract_prompt(c):
    """The same form for one of our module contracts."""
    return prompt(f"{c.behavior}\n\nUse exactly this interface:\n```systemverilog\n{c.header()}\n```")


def reply(row):
    return f"{row['reasoning_trace'].strip()}\n\n```systemverilog\n{row['generated_verilog'].strip()}\n```"


def modules(code):
    return re.findall(r"^\s*module\s+(\w+)", harness.strip_comments(code), re.M)


def usable(row):
    """Reason to drop a row, or None."""
    code = row["generated_verilog"] or ""
    names = modules(code)
    if row["verified"] is not True:
        return "not verified"
    if len(names) != 1:
        return "not exactly one module"
    if names[0] in EVAL_NAMES:
        return "evaluation module"
    if harness.screen(code):
        return "breaks our RTL rules"
    if not row["reasoning_trace"]:
        return "no reasoning"
    return None


def load(path):
    with open(path) as f:
        return [json.loads(x) for x in f]


def prepare(rows, count, held_out=60, seed=0):
    """Return (training rows, held-out rows, counts of dropped rows).

    count(text) gives tokens. Clocked designs come first because protocol logic needs them.
    Held-out designs share no module name with training, so near copies do not leak.
    """
    dropped, keep, seen = {}, [], set()
    for row in rows:
        why = usable(row)
        key = re.sub(r"\s+", "", row["ground_truth"] or "")
        if not why and key in seen:
            why = "duplicate"
        if why:
            dropped[why] = dropped.get(why, 0) + 1
            continue
        seen.add(key)
        code = row["generated_verilog"]
        keep.append(dict(row, name=modules(code)[0], clocked="posedge" in code or "negedge" in code))
    r = random.Random(seed)
    r.shuffle(keep)
    held = [x for x in keep if x["clocked"]][:held_out]
    names = {x["name"] for x in held}
    train = [x for x in keep if x["name"] not in names]
    dropped["name used in held-out set"] = len(keep) - len(train) - len(held)
    train.sort(key=lambda x: not x["clocked"])  # stable, so each part stays shuffled
    for x in train + held:
        x["tokens"] = count(x["question"]) + count(reply(x)) + 80
    return train, held, dropped


def encode(tok, row, max_tokens):
    """Token ids with the prompt masked out of the loss, or None if too long to fit whole."""
    messages = row["messages"] if "messages" in row else prompt(row["question"])
    answer = row["answer"] if "answer" in row else reply(row)
    head = tok.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
    a = tok(head, add_special_tokens=False)["input_ids"]
    b = tok(answer + "<|im_end|>\n", add_special_tokens=False)["input_ids"]
    if len(a) + len(b) > max_tokens:
        return None
    return dict(input_ids=a + b, labels=[-100] * len(a) + b)
