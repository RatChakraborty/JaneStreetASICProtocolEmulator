"""Compares newer open models on our own work: the held-out repairs, and the FIFO and UART written from their contracts.

    python -m asicgen.model_test RUN start MODEL
    python -m asicgen.model_test RUN step

Prompts and checks are those of the pipeline. The models think before they answer, as their makers recommend, which the
older coder does not do.
"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor

from . import coder, contract, kaggle, repair_test, score
from .contract import ROOT
from .train import repair

MODELS = {
    "qwen4-35b": dict(repo="unsloth/Qwen4-35B-A3B-GGUF", revision="3260a77d6f04ad2a5b227b1915b6a1d148140fad",
                      files=["UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf",
                             "UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf"], template={"reasoning_effort": "high"}),
    "qwen3.8-27b": dict(repo="unsloth/Qwen3.8-27B-GGUF", revision="4af51b3542f775b0a8e4b310bfb3f17e01c306c9",
                        files=["Qwen3.8-27B-UD-Q4_K_M.gguf"], template={"reasoning_effort": "medium"}),
}
MODULES = ("uart_tx", "sync_fifo")


def requests(xs):
    """The modules first, then every repair once, then more of both."""
    def ask(id, messages):
        return kaggle.request(id, messages, temperature=1.0, max_tokens=14000)
    build = [ask(m, coder.generate(contract.load(m)[0])) for m in MODULES for _ in range(4)]
    fix = [ask(str(i), repair.messages(x)[0]) for i, x in enumerate(xs)]
    return build + fix + build + fix


def start(state, name):
    m = MODELS[name]
    ref = kaggle.submit_gguf(state.parent.name, m["repo"], m["revision"], m["files"], requests(repair_test.load()),
                             m["template"], kernel="asicgen-" + name.replace(".", "-"))
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps(dict(model=name, **m, job=ref), indent=1) + "\n")
    return "submitted"


def grade(texts, xs):
    texts = {k: v for k, v in texts.items() if v}
    ids = [i for i in range(len(xs)) if str(i) in texts]
    right = repair_test.grade([xs[i] for i in ids], {str(k): texts[str(i)] for k, i in enumerate(ids)})
    out = dict(repairs=sum(len(texts[str(i)]) for i in ids), repaired=sum(right), modules_seen=len(ids),
               modules_repaired=sum(n > 0 for n in right), right={str(i): n for i, n in zip(ids, right)}, builds={})
    for m in MODULES:
        spec = contract.load(m)
        codes = [coder.extract(t, m) for t in texts.get(m, [])]
        with ThreadPoolExecutor(2) as ex:
            s = list(ex.map(lambda c: score.score(c, *spec) if c else None, codes))
        out["builds"][m] = dict(tries=len(codes), answered=sum(map(bool, codes)), compiled=sum(bool(x and x.lint) for x in s),
                                correct=sum(bool(x and x.synth and x.correctness == 1) for x in s),
                                tests_passed=sorted((round(x.correctness, 2) if x else 0 for x in s), reverse=True))
    return out


def step(state):
    s = json.loads(state.read_text())
    if "result" not in s:
        d = kaggle.wait(s["job"], state.parent.name, limit_s=14400)
        (state.parent / "answers.json").write_text(json.dumps(dict(texts=d["texts"], info=d["info"])))
        s.update(log=d["log"], result=grade(d["texts"], repair_test.load()))
        state.write_text(json.dumps(s, indent=1) + "\n")
    r = s["result"]
    return (f"finished: {r['repaired']} of {r['repairs']} repairs right, {r['modules_repaired']} of {r['modules_seen']} modules, "
            f"builds {json.dumps(r['builds'])}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("action", choices=["start", "step"])
    ap.add_argument("model", nargs="?", choices=MODELS)
    a = ap.parse_args()
    f = ROOT / "runs" / a.run / "model.json"
    print(start(f, a.model) if a.action == "start" else step(f))
