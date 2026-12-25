"""Gives the held-out broken modules to a model on Kaggle and counts the ones it repairs.

    python -m asicgen.repair_test RUN start [--model MODEL] [--adapter RELEASE] [--samples N]
    python -m asicgen.repair_test RUN step

Compare the same examples with and without the repair adapter. The adapter is worth keeping only if it is clearly better.
"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import coder, kaggle
from .contract import ROOT
from .train import repair

HELD_OUT = ROOT / "runs" / "repair-1" / "held_out.jsonl"
KERNEL = "asicgen-repair"


def load(path=HELD_OUT):
    return [json.loads(x) for x in Path(path).read_text().splitlines()]


def grade(xs, texts):
    """[number of right repairs per example], checked with the example's own tests."""
    jobs = [(x, coder.extract(t, x["name"])) for i, x in enumerate(xs) for t in texts[str(i)]]
    with ThreadPoolExecutor(4) as ex:
        ok = list(ex.map(lambda j: repair.fixed(j[1], j[0]), jobs))
    out, k = [], 0
    for i in range(len(xs)):
        n = len(texts[str(i)])
        out.append(sum(ok[k:k + n]))
        k += n
    return out


def start(state, model, adapter, samples):
    xs = load()
    reqs = [kaggle.request(str(i), repair.messages(x)[0], n=samples, temperature=0.6, max_tokens=3000) for i, x in enumerate(xs)]
    ref = kaggle.submit(state.parent.name, model, reqs, context=8192, limit_s=7200, kernel=KERNEL,
                        adapter=kaggle.release_adapter(adapter) if adapter else None)
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps(dict(model=model, adapter=adapter, samples=samples, examples=len(xs), job=ref), indent=1) + "\n")
    return "submitted"


def step(state):
    s, xs = json.loads(state.read_text()), load()
    if "repaired" in s:
        return "finished"
    texts = kaggle.wait(s["job"], state.parent.name)["texts"]
    right = grade(xs, texts)
    by = {}
    for x, n in zip(xs, right):
        a = by.setdefault(str(x["bugs"]), [0, 0])
        a[0], a[1] = a[0] + n, a[1] + s["samples"]
    s.update(repaired=sum(right), of=len(xs) * s["samples"], solved_once=sum(n > 0 for n in right), right_by_bugs=by, right=right)
    state.write_text(json.dumps(s, indent=1) + "\n")
    (state.parent / "answers.json").write_text(json.dumps(texts))
    return f"finished: {s['repaired']} of {s['of']} repairs right, {s['solved_once']} of {len(xs)} modules repaired at least once"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("action", choices=["start", "step"])
    ap.add_argument("--model", default=kaggle.CODER_32B)
    ap.add_argument("--adapter")
    ap.add_argument("--samples", type=int, default=2)
    a = ap.parse_args()
    f = ROOT / "runs" / a.run / "repair.json"
    print(start(f, a.model, a.adapter, a.samples) if a.action == "start" else step(f))
