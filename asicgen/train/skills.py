"""Several LoRA adapters on one Qwen4 base: one per skill, and one for all skills together.

    python -m asicgen.train.skills RUN trial                  measures the training time and memory on Kaggle
    python -m asicgen.train.skills RUN collect                the plain model answers training items
    python -m asicgen.train.skills RUN prepare SOURCE [...]   training data from the right answers of these runs, to be pushed
    python -m asicgen.train.skills RUN train COMMIT           trains the adapters on that data, as of a pushed commit
    python -m asicgen.train.skills RUN test TRAINED           held-out items, answered with and without adapters
    python -m asicgen.train.skills RUN control TRAINED TEST [HOURS]   plain answers for the items of an earlier test, and more modules to write
    python -m asicgen.train.skills RUN step                   collects whichever job the run has

Skills: write a module from its contract, repair a broken module, and read a contract exactly (what is this output now?), which is
the verifier's work. Every item is checked by tools, so the model learns only from its own answers that proved right, with the reasoning
that led to them. Held-out families of modules never enter the training data.
"""
import argparse
import collections
import gzip
import hashlib
import json
import lzma
import math
import random
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .. import coder, harness, kaggle, model_test, repair_test, verifier
from ..contract import ROOT
from . import practice, repair, tasks

BASE = "qwen4-35b"
SKILLS = ("write", "repair", "read")
TRAINER, TESTER = "asicgen-adapters", "asicgen-adapter-test"
LENGTH, STEPS, ROWS = 4096, 40, 160     # longer texts do not fit in GPU memory and take seven times as long; 40 steps of 4 show each once
SLOTS = 8
INSTALL = ["pip install -q unsloth==2026.12.16 'gguf>=0.17.0' tiktoken", "pip install -q --upgrade 'transformers>=5.26'"]
RAW = "https://raw.githubusercontent.com/RatChakraborty/JaneStreetASICProtocolEmulator"
TARGETS = ["q_proj", "k_proj", "v_proj", "o_proj", "in_proj_qkv", "in_proj_z", "out_proj"]


# ---- items

def read_item(t, seed):
    """A question on one output of a practice module, late enough in a test to depend on the state. Its answer is known."""
    r = random.Random(f"{t.id}/{seed}")
    c = t.contract
    names = sorted(t.scenarios)
    for _ in range(200):
        n = r.choice(names)
        v = t.scenarios[n]
        k, after, p = r.randrange(2, min(len(v), 40)), r.randrange(2), r.choice(c.outputs)
        rows = harness.expected(c, t.model, v)
        right = rows[2 * k + after][p.name]
        # The wrong option is what this output shows elsewhere in the test, so it cannot be excluded at sight.
        others = sorted({x[p.name] for x in rows} - {right, None})
        changed = len({x[p.name] for x in rows[max(0, 2 * k - 5):2 * k + 2]}) > 1
        if right is not None and others and (changed or r.random() < 0.1):
            q = dict(sequence=n, cycle=k, after=after, port=p.name,
                     options=sorted(format(x, f"0{p.width}b") for x in (right, r.choice(others))))
            return dict(id=f"read/{t.id}/{seed}", messages=verifier.question(c, t.scenarios, q), right=right)
    return None


def items(held_out):
    """{id: item}. An item holds the prompt and what is needed to check an answer."""
    out = []
    bank = tasks.bank(12, tasks.HELD_OUT if held_out else None)
    if held_out:
        out += [dict(id=f"write/{t.id}", messages=coder.generate(t.contract)) for t in bank]
        broken = repair_test.load()
    else:
        rows = [json.loads(x) for x in gzip.open(ROOT / "runs" / "repair-1" / "train.jsonl.gz", "rt")]
        # More than one bug first: single ones are mostly easy.
        broken = sorted(rows, key=lambda x: (-x["bugs"], x["name"]))[:220]
    out += [dict(id=f"repair/{i}", messages=repair.messages(x)[0], example=x) for i, x in enumerate(broken)]
    out += [x for t in bank for seed in range(3 if held_out else 2) if (x := read_item(t, seed))]
    return {x["id"]: x for x in out}


def right(item, text):
    kind, _, rest = item["id"].partition("/")
    if kind == "write":
        return practice.judge((tasks.load(rest), text))["verdict"] == "right"
    if kind == "repair":
        code = coder.extract(text, item["example"]["name"])
        return bool(code) and bool(repair.fixed(code, item["example"]))
    got = re.findall(r"ANSWER:\W*(\d+|None)", text)
    return bool(got) and got[-1] == str(item["right"])


# ---- jobs

def _file(run):
    return ROOT / "runs" / run / "skills.json"


def _save(run, s):
    _file(run).parent.mkdir(parents=True, exist_ok=True)
    _file(run).write_text(json.dumps(s, indent=1) + "\n")


def ask(run, reqs, kernel, **kw):
    m = model_test.MODELS[BASE]
    return kaggle.submit_gguf(run, m["repo"], m["revision"], m["files"], reqs, m["template"], kernel=kernel, **{"limit_s": 21600, **kw})


def collect(run):
    xs = list(items(False).values())
    random.Random(0).shuffle(xs)
    reqs = [kaggle.request(x["id"], x["messages"], temperature=1.0, max_tokens=14000) for x in xs]
    _save(run, dict(kind="collect", job=ask(run, reqs, "asicgen-skills", keep_reasoning=True)))
    return f"submitted {len(reqs)} items"


def training_rows(sources):
    """{skill: rows} of right answers with their reasoning, from collect runs and practice runs of the same base model."""
    out = collections.defaultdict(list)
    for run in sources:
        if (ROOT / "runs" / run / "practice.json").exists():
            s, graded = practice.read(run)
            if s["held_out"] or s["model"] != BASE:
                raise ValueError(f"{run} is on held-out families or from another model")
            asked = json.loads((ROOT / "runs" / run / "asked.json").read_text()) if s["fix"] else {}
            for k, rows in graded.items():
                first = coder.generate(tasks.load(k.split("/")[0]).contract)
                share = sum(x["verdict"] == "right" for x in rows) / len(rows)
                out["repair" if s["fix"] else "write"] += [
                    dict(messages=[*first, *asked.get(k, [])], reasoning=x.get("reasoning", ""), answer=x["text"], share=share)
                    for x in rows if x["verdict"] == "right"]
        else:
            all_items = items(False)
            for k, rows in json.loads(gzip.open(ROOT / "runs" / run / "answers.json.gz", "rt").read()).items():
                out[k.split("/")[0]] += [dict(messages=all_items[k]["messages"], reasoning=x["reasoning"], answer=x["text"],
                                              share=sum(y["right"] for y in rows) / len(rows)) for x in rows if x["right"]]
    # Items that the model sometimes gets wrong teach the most. The length limit is checked again with real tokens.
    return {k: sorted((r for r in v if r["reasoning"] and len(r["reasoning"]) + len(r["answer"]) < 3.2 * LENGTH),
                      key=lambda r: r["share"])[:ROWS] for k, v in out.items()}


def push_training(run, adapters, trial=None, hours=8.5, **data):
    """data is rows={id: row}, or data={"url", "sha256"} for a file."""
    m = model_test.MODELS[BASE]
    job = dict(id=run, repo=m["repo"], revision=m["revision"], files=m["files"], template=m["template"], install=INSTALL, targets=TARGETS,
               rank=16, lr=1e-4, accumulate=1 if trial else 4, length=LENGTH, trial=trial, adapters=adapters,
               deadline_s=int(hours * 3600) - 1500, **data)
    kaggle.push_packed("adapters.py", job, TRAINER, int(hours * 3600))
    return TRAINER


def trial(run):
    texts = json.loads((ROOT / "runs" / "new-qwen4" / "answers.json").read_text())["texts"]
    long = "\n".join(t for v in texts.values() for t in v)[:60000]
    row = dict(messages=[dict(role="user", content="Write modules.")], reasoning="", answer=long)
    lengths = [3072, 4096, 5120, 6144]
    _save(run, dict(kind="trial", job=push_training(run, {"trial": dict(rows=["0"], steps=8)}, trial=lengths, hours=1.5, rows={"0": row})))
    return "submitted a trial"


def prepare(run, sources):
    """Write the training data. It has to be pushed before "train", because the job downloads it from the repository."""
    rows = {k: v for k, v in training_rows(sources).items() if len(v) >= 40}
    data = {f"{k}/{i}": x for k, v in rows.items() for i, x in enumerate(v)}
    raw = lzma.compress(json.dumps(data).encode())
    _file(run).parent.mkdir(parents=True, exist_ok=True)
    (_file(run).parent / "data.json.xz").write_bytes(raw)
    plan = {k: dict(rows=[f"{k}/{i}" for i in range(len(v))], steps=STEPS) for k, v in rows.items()}
    mixed = list(data)
    random.Random(0).shuffle(mixed)
    # The joint adapter gets as many steps as the separate ones together, so it sees every row as often.
    plan["all"] = dict(rows=mixed, steps=STEPS * len(plan))
    _save(run, dict(kind="train", sources=sources, plan=plan, sha256=hashlib.sha256(raw).hexdigest()))
    return json.dumps({k: len(v["rows"]) for k, v in plan.items()})


def train(run, commit):
    s = json.loads(_file(run).read_text())
    url = f"{RAW}/{commit}/runs/{run}/data.json.xz"
    if hashlib.sha256(urllib.request.urlopen(url, timeout=120).read()).hexdigest() != s["sha256"]:
        raise ValueError("the pushed data differs")
    s["job"] = push_training(run, s["plan"], data=dict(url=url, sha256=s["sha256"]))
    _save(run, s)
    return "submitted"


def test(run, trained):
    names = list(json.loads(_file(trained).read_text())["done"])
    pick = random.Random(0)
    by = collections.defaultdict(list)
    for x in items(True).values():
        by[x["id"].split("/")[0]].append(x)
    # Six hours allow about 2.2 million tokens. A read answer takes 8,500, so there is one question per module. The plain model
    # already repairs nearly everything, so the repairs with the most bugs are enough.
    by["read"] = [pick.choice(v) for v in _grouped(by["read"], lambda x: x["id"].rsplit("/", 1)[0])]
    by["repair"] = sorted(by["repair"], key=lambda x: -x["example"].get("bugs", 1))[:30]
    blocks = []
    for skill, xs in by.items():
        pick.shuffle(xs)
        # The server answers requests with the same adapter together, so a block holds as many items as it has slots, and
        # follows itself for each variant. A job that runs out of time still compares like with like.
        blocks += [(skill, xs[i:i + SLOTS]) for i in range(0, len(xs), SLOTS)]
    pick.shuffle(blocks)
    reqs = []
    for skill, xs in blocks + [b for b in blocks if b[0] == "write"]:       # writing is what the pipeline needs most
        for a in (None, *(n for n in (skill, "all") if n in names)):
            reqs += [dict(kaggle.request(f"{x['id']}#{a or 'plain'}", x["messages"], temperature=1.0, max_tokens=14000), adapter=a) for x in xs]
    _save(run, dict(kind="test", trained=trained, job=ask(run, reqs, TESTER, slots=SLOTS, adapters=dict(kernel=TRAINER, names=names))))
    return f"submitted {len(reqs)} answers"


def control(run, trained, earlier, hours=4):
    """The first test asked for plain answers in a way that switched all adapters on, so its plain arm is asked again here."""
    names = list(json.loads(_file(trained).read_text())["done"])
    xs, pick = items(True), random.Random(1)
    with gzip.open(_file(earlier).parent / "answers.json.gz", "rt") as f:
        asked = sorted({k.split("#")[0] for k in json.load(f)})
    write = [x for k, x in sorted(xs.items()) if k.startswith("write/")]
    other = [xs[k] for k in asked if not k.startswith("write/")]
    pick.shuffle(write)
    pick.shuffle(other)
    reqs = []
    for rows, arms in ((write, (None, "write")), (other, (None,)), (write, (None, "write"))):
        for i in range(0, len(rows), SLOTS):
            reqs += [dict(kaggle.request(f"{x['id']}#{a or 'plain'}", x["messages"], temperature=1.0, max_tokens=14000), adapter=a)
                     for a in arms for x in rows[i:i + SLOTS]]
    _save(run, dict(kind="test", trained=trained, earlier=earlier,
                    job=ask(run, reqs, TESTER, slots=SLOTS, seed=1, limit_s=int(float(hours) * 3600), adapters=dict(kernel=TRAINER, names=names))))
    return f"submitted {len(reqs)} answers"


def _grouped(xs, key):
    out = collections.defaultdict(list)
    for x in xs:
        out[key(x)].append(x)
    return list(out.values())


def compare(results):
    """{skill: {variant: [right, answers]}} and the sign test of each adapter against the plain model on the same items."""
    table, by = {}, collections.defaultdict(dict)
    for id, rows in results.items():
        item, _, variant = id.partition("#")
        a = table.setdefault(item.split("/")[0], {}).setdefault(variant, [0, 0])
        a[0] += sum(rows)
        a[1] += len(rows)
        by[item][variant] = sum(rows) / len(rows)
    chance = {}
    for skill in table:
        for v in table[skill]:
            if v == "plain":
                continue
            d = [x[v] - x["plain"] for i, x in by.items() if i.startswith(skill + "/") and v in x and "plain" in x]
            up, down = sum(x > 0 for x in d), sum(x < 0 for x in d)
            n = up + down
            chance.setdefault(skill, {})[v] = dict(better=up, worse=down,
                                                   p=round(sum(math.comb(n, k) for k in range(up, n + 1)) / 2 ** n, 4) if n else 1.0)
    return dict(right=table, against_plain=chance)


def step(run):
    s = json.loads(_file(run).read_text())
    if "result" not in s and "done" not in s:
        d = kaggle.wait(s["job"], run, limit_s=34000)
        s["log"] = d["log"]
        if s["kind"] in ("trial", "train"):
            if d["log"].get("error"):
                _save(run, s)
                return "finished with an error: " + d["log"]["error"][-1500:]
            s["done"] = {k: dict(steps=len(v["losses"]), first=v["losses"][:5], last=v["losses"][-5:]) for k, v in d["log"]["adapters"].items()}
        else:
            held = s["kind"] == "test"
            xs = items(held)
            jobs = [(k, xs[k.split("#")[0]], t) for k, ts in d["texts"].items() for t in ts]
            with ThreadPoolExecutor(4) as ex:
                ok = list(ex.map(lambda j: right(*j[1:]), jobs))
            graded = collections.defaultdict(list)
            for (k, _, t), y in zip(jobs, ok):
                graded[k].append(dict(right=y, text=t, **{a: b for a, b in d["info"][k][len(graded[k])].items() if a in ("reasoning", "tokens")}))
            with gzip.open(_file(run).parent / "answers.json.gz", "wt") as f:
                json.dump(graded, f)
            flat = {k: [x["right"] for x in v] for k, v in graded.items()}
            s["result"] = compare(flat if held else {k + "#plain": v for k, v in flat.items()})
            if s.get("earlier"):
                with gzip.open(_file(s["earlier"]).parent / "answers.json.gz", "rt") as f:
                    for k, v in json.load(f).items():
                        flat.setdefault(k, []).extend(x["right"] for x in v)
                s["pooled"] = compare(flat)
        _save(run, s)
    return "finished: " + json.dumps(s.get("result") or s["done"])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("action", choices=["trial", "collect", "prepare", "train", "test", "control", "step", "start"])
    ap.add_argument("sources", nargs="*")
    a = ap.parse_args()
    # "start KIND ..." is the form that the waiting loops use.
    if a.action == "start":
        a.action, *a.sources = a.sources
    print(dict(trial=lambda: trial(a.run), collect=lambda: collect(a.run), prepare=lambda: prepare(a.run, a.sources), train=lambda: train(a.run, *a.sources),
               test=lambda: test(a.run, *a.sources), control=lambda: control(a.run, *a.sources),
               step=lambda: step(a.run))[a.action]())
