"""Runs on a Kaggle T4 x2 machine: trains several LoRA adapters, one after the other, on one frozen GGUF model.

JOB["rows"], or the file at JOB["data"], maps a row's id to {"messages", "reasoning", "answer"}. JOB["adapters"] maps a name to
{"rows": [ids], "steps": n}. Each result is NAME.gguf for llama.cpp.
A trial run reports the time and memory per training length instead of a useful adapter.
"""
import base64
import gc
import glob
import hashlib
import json
import lzma
import math
import os
import random
import shutil
import subprocess
import sys
import time
import traceback
import urllib.request

JOB = json.loads(lzma.decompress(base64.b85decode("__JOB__")))
T0 = time.time()
LOG = {"seconds": {}, "notes": [], "adapters": {}}


def mark(name):
    LOG["seconds"][name] = round(time.time() - T0)
    print(name, LOG["seconds"][name], flush=True)
    save()


def note(text):
    LOG["notes"].append(str(text)[-3000:])
    print(str(text)[-3000:], flush=True)
    save()


def save():
    json.dump({"job": JOB["id"], "texts": {}, "log": LOG}, open("replies.tmp", "w"))
    os.replace("replies.tmp", "replies.json")


def sh(cmd):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(cmd[:200] + "\n" + (r.stdout + r.stderr)[-2500:])
    return r.stdout


def encode(tok, row):
    """Token ids, and labels that leave out the prompt. The model learns its reasoning together with the answer.

    The model's own chat template writes both parts, so the text has exactly the form that it produces itself.
    """
    kw = dict(tokenize=False, **JOB["template"])
    head = tok.apply_chat_template(row["messages"], add_generation_prompt=True, **kw)
    reply = dict(role="assistant", content=row["answer"].strip(), reasoning_content=row.get("reasoning", "").strip())
    text = tok.apply_chat_template([*row["messages"], reply], add_generation_prompt=False, preserve_thinking=True, **kw).rstrip()
    if not text.startswith(head) or not text.endswith("<|im_end|>"):
        raise ValueError("unexpected chat template: " + repr(text[-300:]))
    a = tok(head, add_special_tokens=False)["input_ids"]
    # Encoded apart, as in use, where the prompt ends before the model starts to write.
    b = tok(text[len(head):], add_special_tokens=False)["input_ids"]
    return a + b, [-100] * len(a) + b


def pad(ids, labels, size, fill):
    """Fill a text up to a multiple of size. The model prepares itself again for every new length, which takes about a
    minute, so all texts share a few lengths. Nothing is learned from the filling, and no earlier token sees it."""
    n = -len(ids) % size
    return ids + [fill] * n, labels + [-100] * n


def load_rows():
    if "rows" in JOB:
        return JOB["rows"]
    raw = urllib.request.urlopen(JOB["data"]["url"], timeout=300).read()
    if hashlib.sha256(raw).hexdigest() != JOB["data"]["sha256"]:
        raise ValueError("the training data changed")
    return json.loads(lzma.decompress(raw))


def memory():
    import torch
    return dict(gpu=[round(torch.cuda.max_memory_allocated(i) / 1e9, 2) for i in range(torch.cuda.device_count())],
                ram=sh("free -g | sed -n 2p").split()[2])


def main():
    mark("begin")
    data = load_rows()
    note(sh("python --version; nvidia-smi --query-gpu=name,memory.total --format=csv; free -g; df -h /tmp /kaggle/working"))
    for cmd in JOB["install"]:
        sh(cmd)
    mark("installed")
    note(sh("pip list 2>/dev/null | grep -iE '^(torch|transformers|unsloth|peft|trl|triton|bitsandbytes|gguf) '"))
    os.environ["CUDA_VISIBLE_DEVICES"] = JOB.get("gpus", "0")
    from huggingface_hub import hf_hub_download
    folder = "/tmp/model"
    for f in JOB["files"]:
        hf_hub_download(JOB["repo"], f, revision=JOB["revision"], local_dir=folder)
    mark("downloaded")
    from unsloth import FastLanguageModel
    import torch
    model, tok = FastLanguageModel.from_pretrained(folder, gguf_file=JOB["files"][0], gguf_packed=True, offload_layers="auto", load_in_4bit=False,
                                                   max_seq_length=JOB["length"], dtype=torch.float16, text_only=True)
    tok = getattr(tok, "tokenizer", tok)
    mark("loaded")
    model = FastLanguageModel.get_peft_model(model, r=JOB["rank"], lora_alpha=JOB["rank"], lora_dropout=0, bias="none",
                                             target_modules=JOB["targets"], use_gradient_checkpointing="unsloth", random_state=0)
    params = {n: p for n, p in model.named_parameters() if p.requires_grad}
    note(dict(trainable=sum(p.numel() for p in params.values()), tensors=len(params), memory=memory()))
    first = {n: p.detach().cpu().clone() for n, p in params.items()}
    model.train()
    for name, a in JOB["adapters"].items():
        # Every adapter starts from the same fresh weights.
        with torch.no_grad():
            for n, p in params.items():
                p.copy_(first[n])
        LOG["adapters"][name] = train(model, tok, params, [data[i] for i in a["rows"]], a["steps"])
        out = f"/tmp/{name}"
        shutil.rmtree(out, ignore_errors=True)
        model.save_pretrained(f"/kaggle/working/{name}")
        try:
            model.save_pretrained_gguf(out, tok, save_method="lora", quantization_method="f16")
            found = sorted(glob.glob(f"{out}*/**/*.gguf", recursive=True), key=os.path.getsize)
            note(f"{name}: {found}")
            shutil.copy(found[-1], f"/kaggle/working/{name}.gguf")
        except Exception:  # noqa: BLE001 - the plain adapter is saved and can be converted later
            note(f"{name} export: " + traceback.format_exc())
        mark(name)


def train(model, tok, params, rows, limit):
    import torch
    rows = [encode(tok, r) for r in rows]
    used = [r for r in rows if len(r[0]) <= JOB["length"]]
    note("a training text starts with " + repr(tok.decode(rows[0][0][:60])) + " and the learned part with "
         + repr(tok.decode([i for i in rows[0][1] if i != -100][:60])))
    log = dict(rows=len(rows), used=len(used), tokens=sorted(len(r[0]) for r in used), losses=[], steps=[])
    if JOB.get("trial"):
        used = [(r[0][:n], r[1][:n]) for r in rows[:1] for n in JOB["trial"]]
    if not used:
        raise ValueError("no training row fits the length limit")
    decay = torch.optim.AdamW(params.values(), lr=JOB["lr"], weight_decay=0.0)
    scaler = torch.amp.GradScaler("cuda", init_scale=2048)      # larger scales overflow on this model in float16
    rng, order, seen = random.Random(0), [], 0
    for step in range(limit):
        if time.time() - T0 > JOB["deadline_s"]:
            note("stopped at the deadline")
            break
        t, total = time.time(), 0.0
        torch.cuda.reset_peak_memory_stats()
        for g in decay.param_groups:
            g["lr"] = JOB["lr"] * min(1, (step + 1) / max(1, limit // 20)) * 0.5 * (1 + math.cos(math.pi * step / limit))
        for _ in range(JOB["accumulate"]):
            if not order:
                order = list(range(len(used)))
                if not JOB.get("trial"):
                    rng.shuffle(order)
            ids, labels = used[order.pop(0)]
            seen += len(ids)
            ids, labels = pad(ids, labels, JOB.get("pad", 1024), tok.convert_tokens_to_ids("<|im_end|>"))
            x, y = (torch.tensor([v], device="cuda:0") for v in (ids, labels))
            with torch.autocast("cuda", dtype=torch.float16):
                loss = model(input_ids=x, attention_mask=torch.ones_like(x), labels=y).loss / JOB["accumulate"]
            scaler.scale(loss).backward()
            total += loss.item()
        scaler.unscale_(decay)
        norm = torch.nn.utils.clip_grad_norm_(params.values(), 1.0).item()
        scaler.step(decay)
        scaler.update()
        decay.zero_grad(set_to_none=True)
        log["losses"].append(round(total, 4))
        if step < 12 or step % 10 == 0:
            log["steps"].append(dict(step=step, seconds=round(time.time() - t, 1), norm=round(norm, 3), last=len(ids), memory=memory()))
            print(step, log["losses"][-1], log["steps"][-1], flush=True)
            save()
    gc.collect()
    torch.cuda.empty_cache()
    return dict(log, tokens_seen=seen)


try:
    main()
except BaseException:  # noqa: BLE001 - the log has to reach us
    LOG["error"] = traceback.format_exc()[-4000:]
    print(LOG["error"], file=sys.stderr, flush=True)
mark("done")
