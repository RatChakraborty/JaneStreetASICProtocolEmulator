import json
from types import SimpleNamespace as NS

import pytest

from asicgen.train import data, equiv, hardware, report

GOOD = "module cnt(input clk, input rst, output reg [3:0] q);\nalways @(posedge clk) if (rst) q <= 4'd0; else q <= q + 4'd1;\nendmodule"


@pytest.mark.parametrize("name,vram,want", [
    ("NVIDIA A100-SXM4-40GB", 40, "A100"), ("NVIDIA A100-SXM4-80GB", 80, "A100-80"), ("Tesla T4", 15, "T4"),
    ("NVIDIA L4", 22, "L4"), ("NVIDIA H100 80GB HBM3", 80, "H100"),
    ("NVIDIA RTX PRO 6000 Blackwell Server Edition", 96, "G4"), ("Tesla V100-SXM2-16GB", 16, "T4")])
def test_gpu_settings_follow_the_attached_device(name, vram, want, monkeypatch):
    monkeypatch.setattr(hardware, "detect", lambda: (name, vram))
    gpu, _ = hardware.select("auto")
    assert gpu.name == want and gpu.batch * gpu.accumulate == 16


def test_wrong_or_missing_gpu_stops_with_instructions(monkeypatch):
    monkeypatch.setattr(hardware, "detect", lambda: ("Tesla T4", 15))
    gpu, text = hardware.select("A100")
    assert gpu is None and "Change runtime type" in text
    monkeypatch.setattr(hardware, "detect", lambda: (None, 0))
    assert hardware.select("auto")[0] is None
    assert hardware.hours(hardware.GPUS["A100"], 54) == pytest.approx(10)


@pytest.mark.parametrize("change,want", [
    (("q + 4'd1", "4'd1 + q"), True), (("+ 4'd1", "+ 4'd2"), False), (("posedge", "negedge"), False),
    (("if (rst)", "if (!rst)"), False), (("endmodule", ""), False), (("module cnt", "module other"), False)])
def test_equivalence_check(change, want):
    assert equiv.same(GOOD, GOOD.replace(*change), "cnt") is want


def row(k=0, **kw):
    code = GOOD.replace("cnt", f"cnt{k}")
    return dict(question=f"Write counter {k}.", ground_truth=code, generated_verilog=code, verified=True,
                reasoning_trace="Count up.", **kw)


def test_only_clean_verified_examples_are_used():
    rows = [row(k) for k in range(20)] + [row(1), {**row(30), "verified": False},
            {**row(31), "generated_verilog": GOOD.replace("cnt", "uart_tx")},
            {**row(32), "generated_verilog": GOOD.replace("endmodule", "initial q = 0;\nendmodule")}]
    train, held, dropped = data.prepare(rows, len, held_out=5)
    assert len(held) == 5 and len(train) == 15
    assert not {x["name"] for x in train} & {x["name"] for x in held}
    assert dropped["duplicate"] == dropped["not verified"] == dropped["evaluation module"] == 1
    assert dropped["breaks our RTL rules"] == 1


class FakeGitHub(report.GitHub):
    """Keeps files in memory and records what would be sent."""

    def __init__(self):
        super().__init__("me/repo", "SECRET")
        self.sent, self.fail = [], False

    def call(self, method, url, body=None, raw=None):
        if self.fail:
            raise OSError("offline")
        self.sent.append((method, url, body))
        return {"sha": "x", "assets": [], "upload_url": "https://u/x{?name}", "html_url": "https://r"}


def test_reporter_publishes_failures_and_survives_an_outage(capsys):
    g = FakeGitHub()
    r = report.Reporter("run", g, every=10**6)
    with pytest.raises(ZeroDivisionError), r.stage("training"):
        r.say("hello")
        1 / 0
    import base64
    doc = json.loads(base64.b64decode(g.sent[-1][2]["content"]))
    assert doc["stage"] == "training FAILED" and "ZeroDivisionError" in doc["error"] and "hello" in doc["log"][0]
    assert "SECRET" not in json.dumps(doc) + repr(g)
    g.fail = True
    r.say("still going", force=True)
    assert "training continues" in capsys.readouterr().out


def test_train_and_publish_with_a_tiny_model(tmp_path):
    """The real training path on a CPU: speed test, training, checkpoint, continue, adapter."""
    torch = pytest.importorskip("torch")
    pytest.importorskip("peft")
    from transformers import Qwen2Config, Qwen2ForCausalLM

    from asicgen.train import run

    class Tok:
        pad_token_id = 0

        def apply_chat_template(self, m, **kw):
            return "".join(x["content"] for x in m)

        def __call__(self, t, **kw):
            return {"input_ids": [1 + ord(c) % 90 for c in t]}
    cfg = Qwen2Config(vocab_size=96, hidden_size=32, intermediate_size=64, num_hidden_layers=2,
                      num_attention_heads=2, num_key_value_heads=1)
    torch.manual_seed(0)
    gpu = hardware.Gpu("test", 0, None, False, "float32", 2, 2, 4)
    rows = data.prepare([row(k) for k in range(30)], len, held_out=2)[0]
    rep = report.Reporter("t", None)
    seen = [rep.status["losses"]]
    model = run.add_lora(Qwen2ForCausalLM(cfg), gpu, rank=4)
    lora = {n: p.detach().clone() for n, p in model.named_parameters() if p.requires_grad}
    enc = [data.encode(Tok(), r, 4096) for r in rows]
    assert enc[0]["labels"][0] == -100 and enc[0]["labels"][-1] == enc[0]["input_ids"][-1]
    assert run.measure_speed(model, Tok(), gpu, enc, tmp_path) > 0
    assert all(torch.equal(p, lora[n]) for n, p in model.named_parameters() if p.requires_grad)
    run.train(model, Tok(), gpu, rows, tmp_path / "out", rep, seconds=600)
    assert seen[0] and rep.status["final_step"] == 7
    assert any(not torch.equal(p, lora[n]) for n, p in model.named_parameters() if p.requires_grad)
    again = report.Reporter("t", None)
    run.train(model, Tok(), gpu, rows, tmp_path / "out", again, seconds=600)
    assert any("continuing from checkpoint-7" in x for x in again.status["log"])
    files = run.adapter_files(model, tmp_path)
    g = FakeGitHub()
    g.release("t", "notes", files)
    assert [x[1].split("name=")[-1] for x in g.sent if x[0] == "POST"][-2:] == list(files)


def test_a_checkpoint_continues_on_a_smaller_gpu(tmp_path, monkeypatch):
    """Smaller passes, and one failure for lack of memory, but the same examples in the same order."""
    torch = pytest.importorskip("torch")
    pytest.importorskip("peft")
    import shutil

    from transformers import Qwen2Config, Qwen2ForCausalLM

    from asicgen.train import run

    rows = [dict(input_ids=[1 + (k * 7 + j) % 90 for j in range(20 + k)], labels=[1] * (20 + k)) for k in range(32)]
    monkeypatch.setattr(run.data, "encode", lambda tok, r, n: r)
    monkeypatch.setattr(run, "measure_speed", lambda *a: 1e-6)
    cfg = Qwen2Config(vocab_size=96, hidden_size=32, intermediate_size=64, num_hidden_layers=1,
                      num_attention_heads=2, num_key_value_heads=1)
    seen, limit = [], [99]
    pad = run.Pad.__call__

    def padded(self, batch):
        seen.append([len(r["input_ids"]) for r in batch])
        return pad(self, batch)
    monkeypatch.setattr(run.Pad, "__call__", padded)

    def go(batch):
        gpu = hardware.Gpu("test", 0, None, False, "float32", batch, 8 // batch, 4)
        torch.manual_seed(0)
        model = run.add_lora(Qwen2ForCausalLM(cfg), gpu, rank=4)
        forward = model.forward

        def limited(**kw):
            if len(kw["input_ids"]) > limit[0]:
                raise torch.OutOfMemoryError("full")
            return forward(**kw)
        model.forward = limited
        rep = report.Reporter("t", None)
        run.train(model, NS(pad_token_id=0), gpu, rows, tmp_path / "out", rep, seconds=600)
        return rep

    arguments = run._arguments
    monkeypatch.setattr(run, "_arguments", lambda gpu, out, **kw: arguments(gpu, out, **{**kw, "save_steps": 3}))
    go(8)
    order = [n for b in seen for n in b]
    shutil.rmtree(tmp_path / "out" / "checkpoint-4")
    seen.clear()
    limit[0] = 2
    rep = go(4)
    assert rep.status["final_step"] == 4
    assert any("out of memory, continuing with 2 sequences" in x for x in rep.status["log"])
    assert max(map(len, seen[-4:])) == 2 and [n for b in seen[-4:] for n in b] == order[24:]


def test_out_of_memory_halves_the_batch(monkeypatch):
    torch = pytest.importorskip("torch")
    pytest.importorskip("transformers")
    from asicgen.train import run

    def speed(model, tok, gpu, rows, out):
        if gpu.batch > 1:
            raise torch.OutOfMemoryError("full")
        return 0.5
    monkeypatch.setattr(run, "measure_speed", speed)
    gpu, s = run.fit_batch(NS(zero_grad=lambda **k: None), None, hardware.GPUS["H100"], [], "", report.Reporter("t", None))
    assert (gpu.batch, gpu.accumulate, s) == (1, 16, 0.5)


def test_every_github_request_has_a_valid_address(monkeypatch):
    """Runs the real client against a small imitation of the GitHub API."""
    import io
    import urllib.error
    seen = []

    def urlopen(req, timeout):
        seen.append((req.method, req.full_url))
        assert req.full_url.startswith("https://") and req.get_header("Authorization") == "Bearer T"
        if "/git/ref/heads/training-results" in req.full_url or "/releases/tags/" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 404, "no", {}, None)
        return io.BytesIO(json.dumps({"default_branch": "claude/x", "object": {"sha": "s"}, "sha": "s", "assets": [],
                                      "upload_url": "https://up/1/assets{?name,label}", "html_url": "h"}).encode())
    monkeypatch.setattr(report.urllib.request, "urlopen", urlopen)
    g = report.GitHub("me/repo", "T")
    g.branch(report.BRANCH)
    g.put("r/status.json", "{}", "m")
    g.release("r", "n", {"a.bin": b"1"})
    base = "https://api.github.com/repos/me/repo"
    assert ("GET", base) in seen and ("GET", base + "/git/ref/heads/claude/x") in seen
    assert ("POST", base + "/git/refs") in seen and ("PUT", base + "/contents/r/status.json") in seen
    assert ("POST", "https://up/1/assets?name=a.bin") in seen


def test_answers_cut_off_by_the_limit_are_counted():
    torch = pytest.importorskip("torch")
    pytest.importorskip("transformers")
    from asicgen.train import run

    class Batch(dict):
        def to(self, d):
            return self

    class Tok:
        pad_token_id, eos_token_id = 0, 1

        def apply_chat_template(self, m, **kw):
            return m

        def __call__(self, text, **kw):
            return Batch(input_ids=torch.tensor([[5, 5]] * len(text)))

        def batch_decode(self, y, **kw):
            return ["".join(chr(96 + t) for t in r if t > 1) for r in y.tolist()]
    model = NS(eval=lambda: None, config=NS(use_cache=False), device=torch.device("cpu"),
               generate=lambda **k: torch.tensor([[5, 5, 2, 1, 0], [5, 5, 2, 3, 4]]))
    assert run.generate(model, Tok(), ["a", "b"], 2, 3, torch.float32) == [("b", 1, False), ("bcd", 3, True)]
