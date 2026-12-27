import ast
import base64
import gzip
import json
import lzma
import re
import time
import types

import pytest

from asicgen import kaggle
from asicgen.train import skills, tasks


def unpack(script):
    return json.loads(lzma.decompress(base64.b85decode(re.search(r'b85decode\("(.*)"\)', script)[1])))


def test_held_out_items_share_no_module_with_training():
    train, held = skills.items(False), skills.items(True)
    fams = lambda xs: {i.split("/")[1].rsplit("-", 1)[0] for i in xs if not i.startswith("repair/")}
    assert fams(held) == set(tasks.HELD_OUT) and not fams(train) & fams(held)
    names = lambda xs: {x["example"]["name"] for i, x in xs.items() if i.startswith("repair/")}
    assert not names(train) & names(held)
    assert {i.split("/")[0] for i in held} == set(skills.SKILLS)


def test_answers_are_checked():
    t = tasks.bank(1)[0]
    x = skills.read_item(t, 0)
    assert skills.right(x, f"so\nANSWER: {x['right']}") and not skills.right(x, f"ANSWER: {x['right'] + 1}") and not skills.right(x, "?")
    assert str(x["right"]) in x["messages"][1]["content"]
    w = dict(id=f"write/{t.id}")
    assert skills.right(w, f"```systemverilog\n{t.reference}\n```") and not skills.right(w, "none")


def test_comparison_pairs_the_same_items():
    r = {f"read/a-{i}#{v}": [v != "plain" or i < 2] for i in range(8) for v in ("plain", "read")}
    c = skills.compare(r)
    assert c["right"]["read"] == {"plain": [2, 8], "read": [8, 8]}
    assert c["against_plain"]["read"]["read"] == dict(better=6, worse=0, p=0.0156)


def test_jobs_name_adapters(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(kaggle, "_push", lambda script, kernel, limit, models, kernels=(): sent.append((script, kernel, kernels)))
    monkeypatch.setattr(kaggle, "owner", lambda: "me")
    monkeypatch.setattr(skills, "_file", lambda run: tmp_path / f"{run}.json")
    skills._save("t", dict(done=dict(write={}, all={})))
    skills.test("x", "t")
    script, kernel, kernels = sent[0]
    job = unpack(script)
    assert kernels == ["me/asicgen-adapters"] and job["adapters"] == ["write", "all"]
    first = [r.get("adapter") for r in job["requests"] if r["id"].startswith("write/")][:3 * skills.SLOTS]
    assert first == [a for a in (None, "write", "all") for _ in range(skills.SLOTS)]
    skills.trial("y")
    assert unpack(sent[1][0])["adapters"]["trial"]["rows"] == ["0"] and sent[1][1] == skills.TRAINER
    compile(sent[1][0], "worker", "exec")


def test_training_refuses_held_out_runs(monkeypatch, tmp_path):
    (tmp_path / "runs" / "p").mkdir(parents=True)
    (tmp_path / "runs" / "p" / "practice.json").write_text("{}")
    monkeypatch.setattr(skills, "ROOT", tmp_path)
    monkeypatch.setattr(skills.practice, "read", lambda run: (dict(held_out=True, model=skills.BASE, fix=None), {}))
    with pytest.raises(ValueError):
        skills.training_rows(["p"])


def test_padding_adds_nothing_to_learn():
    source = (skills.ROOT / "asicgen" / "worker" / "adapters.py").read_text()
    space = {}
    exec(source[source.index("def pad("):source.index("def load_rows(")], space)
    assert space["pad"]([1, 2, 3], [-100, 2, 3], 4, 9) == ([1, 2, 3, 9], [-100, 2, 3, -100])
    assert space["pad"]([1, 2], [1, 2], 2, 9) == ([1, 2], [1, 2])


def test_control_asks_the_plain_model(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(kaggle, "_push", lambda script, kernel, limit, models, kernels=(): sent.append((script, limit)))
    monkeypatch.setattr(kaggle, "owner", lambda: "me")
    monkeypatch.setattr(skills, "_file", lambda run: tmp_path / run / "skills.json")
    skills._save("t", dict(done=dict(write={}, all={})))
    read = next(k for k in skills.items(True) if k.startswith("read/"))
    skills._save("old", {})
    with gzip.open(tmp_path / "old" / "answers.json.gz", "wt") as f:
        json.dump({read + "#read": [], read + "#four": []}, f)
    skills.control("x", "t", "old")
    job = unpack(sent[0][0])
    assert sent[0][1] == 4 * 3600
    assert [r["id"] for r in job["requests"] if r["id"].startswith("read/")] == [read + "#plain"]
    assert all(r["id"].endswith("#" + (r["adapter"] or "plain")) for r in job["requests"])


def test_worker_gives_every_adapter_a_scale():
    """An empty list would switch all adapters on, so the plain model has to ask for zeros."""
    source = (skills.ROOT / "asicgen" / "worker" / "llama.py").read_text()
    ask = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "ask")
    bodies = []

    def request(url, data, headers):
        bodies.append(json.loads(data))
        raise OSError("no server")
    space = dict(JOB=dict(deadline_s=1e12, template={}), T0=0, ADAPTERS=["write", "all"], PORT=1, json=json, time=time, note=lambda x: None,
                 urllib=types.SimpleNamespace(request=types.SimpleNamespace(Request=request, urlopen=None)))
    exec(compile(ast.Module([ask], []), "ask", "exec"), space)
    for adapter in (None, "write", "all"):
        space["ask"](dict(id="x", messages=[], temperature=1, max_tokens=1, adapter=adapter))
    assert [[x["scale"] for x in b["lora"]] for b in bodies] == [[0, 0], [1, 0], [0, 1]]
    assert [x["id"] for x in bodies[0]["lora"]] == [0, 1]
