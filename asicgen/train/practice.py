"""Lets a model write or repair the practice modules, and sorts its answers by the tools' verdict.

    python -m asicgen.train.practice RUN start --model NAME [--held-out] [--tasks N] [--samples N]
    python -m asicgen.train.practice RUN start --model NAME --fix OTHER_RUN     repairs the wrong answers of another run
    python -m asicgen.train.practice RUN step
    python -m asicgen.train.practice OUT export RUN [RUN ...]                    training examples from right answers

Right answers become training data for Track D (written by a teacher) and Track C (repairs of a model's own mistakes).
Whatever fails a test or does not synthesize is not used. Runs on held-out families only measure, and export refuses them.
"""
import argparse
import gzip
import json
import re
from concurrent.futures import ThreadPoolExecutor

from .. import coder, harness, kaggle, model_test, score
from ..contract import ROOT
from . import tasks

KERNEL = "asicgen-practice"
PER_PROBLEM = 2  # wrong answers of one task that go on to repair


def judge(job):
    """Verdict on one answer: right, wrong (with feedback), or none (no module in the text)."""
    t, text = job
    code = coder.extract(text, t.contract.name)
    if not code:
        return dict(verdict="none", text=text)
    s = score.score(code, t.contract, t.model, t.scenarios)
    right = s.lint and s.synth and s.correctness == 1
    return dict(verdict="right" if right else "wrong", text=text, code=code, compiled=s.lint, passed=round(s.correctness, 3),
                match=round(s.match, 3), feedback=s.feedback[:3000], area=round(s.area_um2))


def folder(run):
    return ROOT / "runs" / run


def read(run):
    return json.loads((folder(run) / "practice.json").read_text()), json.loads(gzip.open(folder(run) / "graded.json.gz", "rt").read())


def wrong_answers(run):
    """(task id, code, feedback) for the nearest misses of each task, without repeats."""
    out = []
    for id, rows in read(run)[1].items():
        seen = {}
        for x in rows:
            if x["verdict"] == "wrong":
                seen.setdefault(re.sub(r"\s+", "", harness.strip_comments(x["code"])), x)
        best = sorted(seen.values(), key=lambda x: (-x["passed"], -x["match"]))[:PER_PROBLEM]
        out += [(id.split("/")[0], x["code"], x["feedback"]) for x in best]
    return out


def start(run, model, held_out, count, samples, fix):
    if fix:
        source = read(fix)[0]
        held_out = source["held_out"]
        items = [(f"{id}/{k}", id, coder.repair(tasks.load(id).contract, code, notes))
                 for k, (id, code, notes) in enumerate(wrong_answers(fix))]
    else:
        items = [(t.id, t.id, coder.generate(t.contract)) for t in tasks.bank(count, tasks.HELD_OUT if held_out else None)]
    if model in model_test.MODELS:
        m = model_test.MODELS[model]
        # One sample of everything first, so that a job that runs out of time has seen every task.
        reqs = [kaggle.request(k, p, temperature=1.0, max_tokens=14000) for _ in range(samples) for k, _, p in items]
        job = kaggle.submit_gguf(run, m["repo"], m["revision"], m["files"], reqs, m["template"], kernel="asicgen-" + model.replace(".", "-"),
                                 limit_s=21600, keep_reasoning=True)
    else:
        reqs = [kaggle.request(k, p, n=samples, temperature=0.7, max_tokens=3000) for k, _, p in items]
        job = kaggle.submit(run, model, reqs, context=8192, limit_s=10800, kernel=KERNEL)
    folder(run).mkdir(parents=True, exist_ok=True)
    (folder(run) / "practice.json").write_text(json.dumps(dict(
        model=model, held_out=bool(held_out), fix=fix, samples=samples, asked=len(items), job=job), indent=1) + "\n")
    if fix:
        (folder(run) / "asked.json").write_text(json.dumps({k: p[-2:] for k, _, p in items}))
    return f"submitted {len(items)} prompts"


def summary(graded):
    by = {}
    for id, rows in graded.items():
        a = by.setdefault(id.rsplit("-", 1)[0], dict(tasks=0, solved=0, answers=0, right=0, compiled=0))
        a["tasks"] += 1
        a["solved"] += any(x["verdict"] == "right" for x in rows)
        a["answers"] += len(rows)
        a["right"] += sum(x["verdict"] == "right" for x in rows)
        a["compiled"] += sum(bool(x.get("compiled")) for x in rows)
    return by


def grade(texts, workers=4):
    jobs = [(k, tasks.load(k.split("/")[0]), t) for k, ts in texts.items() for t in ts]
    out = {}
    with ThreadPoolExecutor(workers) as ex:
        for (k, _, _), v in zip(jobs, ex.map(judge, [j[1:] for j in jobs])):
            out.setdefault(k, []).append(v)
    return out


def step(run):
    f = folder(run) / "practice.json"
    s = json.loads(f.read_text())
    if "result" not in s:
        d = kaggle.wait(s["job"], run, limit_s=25000)
        graded = grade(d["texts"])
        for k, rows in graded.items():
            for x, i in zip(rows, d.get("info", {}).get(k, [])):
                x.update(reasoning=i.get("reasoning", ""), tokens=i.get("tokens"), finish=i.get("finish"))
        with gzip.open(folder(run) / "graded.json.gz", "wt") as g:
            json.dump(graded, g)
        s.update(result=summary(graded), log=d.get("log"))
        f.write_text(json.dumps(s, indent=1) + "\n")
    t = {k: sum(x[k] for x in s["result"].values()) for k in ("tasks", "solved", "answers", "right", "compiled")}
    return f"finished: {t['right']} of {t['answers']} answers right, {t['solved']} of {t['tasks']} tasks solved, {t['compiled']} compile"


def examples(run):
    """Training rows {messages, answer} from the right answers of a run, one per distinct module."""
    s, graded = read(run)
    if s["held_out"]:
        raise ValueError(f"{run} is on held-out families")
    asked = json.loads((folder(run) / "asked.json").read_text()) if s["fix"] else {}
    for k, rows in graded.items():
        c, seen = tasks.load(k.split("/")[0]).contract, set()
        prompt = [*coder.generate(c), *asked[k]] if s["fix"] else coder.generate(c)
        for x in rows:
            key = re.sub(r"\s+", "", harness.strip_comments(x.get("code", "")))
            if x["verdict"] == "right" and key not in seen:
                seen.add(key)
                # Only the text before the module and the module itself: a short reason, then the answer.
                text = re.split(r"```", x["text"])[0].strip()[-1200:]
                yield dict(messages=prompt, answer=f"{text}\n\n```systemverilog\n{x['code']}\n```".strip(), model=s["model"],
                           kind="repair" if s["fix"] else "write", task=k)


def export(out, runs):
    rows = [x for r in runs for x in examples(r)]
    folder(out).mkdir(parents=True, exist_ok=True)
    with gzip.open(folder(out) / "train.jsonl.gz", "wt") as f:
        f.writelines(json.dumps(x) + "\n" for x in rows)
    return f"{len(rows)} examples"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("action", choices=["start", "step", "export"])
    ap.add_argument("runs", nargs="*")
    ap.add_argument("--model", default=kaggle.CODER_32B)
    ap.add_argument("--held-out", action="store_true")
    ap.add_argument("--tasks", type=int, default=12)
    ap.add_argument("--samples", type=int, default=4)
    ap.add_argument("--fix")
    a = ap.parse_args()
    print(start(a.run, a.model, a.held_out, a.tasks, a.samples, a.fix) if a.action == "start"
          else step(a.run) if a.action == "step" else export(a.run, a.runs))
