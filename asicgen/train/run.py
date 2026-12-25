"""Tunes the RTL coder with LoRA and measures it before and after.

The notebook in notebooks/train_coder.ipynb calls these steps in order. Everything here
also runs on a CPU with a tiny model, which is how the tests cover it.
"""
import dataclasses
import gc
import json
import random
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, Trainer, TrainerCallback, TrainingArguments
from transformers.trainer_utils import get_last_checkpoint

from .. import coder, contract, score, validate
from . import data, equiv, hardware

MODEL = "Qwen/Qwen2.5-Coder-7B-Instruct"
MODEL_32B = "Qwen/Qwen2.5-Coder-32B-Instruct"
TARGETS = ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]


def check_tools():
    """The evaluator must accept known-good RTL before it judges anything else."""
    for name in sorted(data.EVAL_NAMES):
        s = score.score((contract.ROOT / "tests" / "rtl" / f"{name}.sv").read_text(), *contract.load(name))
        if s.correctness != 1 or not s.synth:
            raise RuntimeError(f"the evaluator rejects known-good {name}: {s.feedback[:500]}")


def load_model(gpu, name=MODEL):
    tok = AutoTokenizer.from_pretrained(name, padding_side="left")
    kw = dict(dtype=getattr(torch, gpu.dtype))
    if torch.cuda.is_available():
        kw["device_map"] = {"": 0}
    if gpu.quantize:
        from transformers import BitsAndBytesConfig
        kw["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=getattr(torch, gpu.dtype))
    return tok, AutoModelForCausalLM.from_pretrained(name, **kw)


# ---- evaluation

def pick_held_out(rows, count):
    """Held-out problems where the equivalence check accepts the verified answer and rejects a bug."""
    def fair(x):
        if equiv.same(x["ground_truth"], x["generated_verilog"], x["name"], timeout=40) is not True:
            return False
        bugs = [m for _, m in validate.mutants(x["generated_verilog"])]
        random.Random(0).shuffle(bugs)
        return any(equiv.same(x["ground_truth"], b, x["name"], timeout=40) is False for b in bugs[:2])
    out = []
    with ThreadPoolExecutor(4) as ex:
        for k in range(0, len(rows), 8):
            part = rows[k:k + 8]
            out += [x for x, ok in zip(part, ex.map(fair, part)) if ok]
            if len(out) >= count:
                break
    return out[:count]


@torch.inference_mode()
def generate(model, tok, prompts, batch, max_new_tokens, dtype, temperature=0.6, note=print):
    """[(answer, tokens, whether the limit cut it off)]"""
    model.eval()
    use_cache, model.config.use_cache = model.config.use_cache, True
    order, out = sorted(range(len(prompts)), key=lambda i: str(prompts[i])), [None] * len(prompts)
    for k in range(0, len(order), batch):
        ids = order[k:k + batch]
        text = [tok.apply_chat_template(prompts[i], tokenize=False, add_generation_prompt=True) for i in ids]
        x = tok(text, return_tensors="pt", padding=True, add_special_tokens=False).to(model.device)
        with torch.autocast(model.device.type, dtype=dtype, enabled=model.device.type == "cuda"):
            y = model.generate(**x, do_sample=True, temperature=temperature, top_p=0.95,
                               max_new_tokens=max_new_tokens, pad_token_id=tok.pad_token_id)
        y = y[:, x["input_ids"].shape[1]:]
        ends = torch.isin(y, torch.tensor([tok.eos_token_id, tok.pad_token_id], device=y.device))
        for i, t, e in zip(ids, tok.batch_decode(y, skip_special_tokens=True), ends):
            cut = not bool(e.any())
            out[i] = t, len(e) if cut else int(e.int().argmax()), cut
        note(f"  generated {min(k + batch, len(order))} of {len(order)}")
    model.config.use_cache = use_cache
    return out


def evaluate(model, tok, gpu, held, label, rep, samples=8, max_new_tokens=8000, seed=1):
    """Held-out problems are checked for equivalence, our two contracts by the project's evaluator.

    The limit is generous because a tuned model reasons before it writes, and an answer cut off in
    its reasoning holds no code. Cut answers are counted, so they are not mistaken for bad RTL.
    """
    torch.manual_seed(seed)
    names = sorted(data.EVAL_NAMES)
    specs = {n: contract.load(n) for n in names}
    prompts = [data.prompt(x["question"]) for x in held] + [
        data.contract_prompt(specs[n][0]) for n in names for _ in range(samples)]
    rep.say(f"{label}: {len(held)} held-out problems and {samples} tries at each of {', '.join(names)}")
    answers = generate(model, tok, prompts, gpu.eval_batch, max_new_tokens, getattr(torch, gpu.dtype), note=rep.say)
    texts = [t for t, _, _ in answers]
    rep.file(f"answers-{label}.json", json.dumps([
        dict(name=n, tokens=k, cut=cut, text=t)
        for n, (t, k, cut) in zip([x["name"] for x in held] + [n for n in names for _ in range(samples)], answers)],
        indent=1))

    def judge(x, t):
        code = coder.extract(t, x["name"])
        return dict(name=x["name"], answered=bool(code),
                    correct=bool(code) and equiv.same(x["ground_truth"], code, x["name"]) is True)

    def grade(n, t):
        code = coder.extract(t, n)
        s = score.score(code, *specs[n]) if code else None
        return dict(module=n, rtl=code, compiles=bool(s and s.lint), synthesizes=bool(s and s.synth),
                    correctness=round(s.correctness, 3) if s else 0.0, area_um2=round(s.area_um2) if s else 0)
    with ThreadPoolExecutor(4) as ex:
        a = list(ex.map(judge, held, texts))
        b = list(ex.map(grade, [n for n in names for _ in range(samples)], texts[len(held):]))
    cut = [c for _, _, c in answers]
    result = dict(max_new_tokens=max_new_tokens, held_out=len(a), held_out_answered=sum(x["answered"] for x in a),
                  held_out_cut=sum(cut[:len(a)]),
                  held_out_correct=sum(x["correct"] for x in a), modules={})
    for n in names:
        rows = [x for x in b if x["module"] == n]
        first = len(a) + names.index(n) * samples
        result["modules"][n] = dict(tries=len(rows), cut=sum(cut[first:first + samples]), compile=sum(x["compiles"] for x in rows),
                                    correct=sum(x["correctness"] == 1 and x["synthesizes"] for x in rows),
                                    mean_correctness=round(sum(x["correctness"] for x in rows) / len(rows), 3),
                                    best=max(x["correctness"] for x in rows))
    rep.say(f"{label}: {json.dumps(result)}")
    rep.update(force=True, **{label: result, f"{label}_samples": b})
    return result


# ---- training

def add_lora(model, gpu, rank=32):
    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
    if gpu.quantize:
        model = prepare_model_for_kbit_training(model, gradient_checkpointing_kwargs={"use_reentrant": False})
    model.config.use_cache = False
    return get_peft_model(model, LoraConfig(r=rank, lora_alpha=2 * rank, lora_dropout=0.05,
                                            target_modules=TARGETS, task_type="CAUSAL_LM"))


class Pad:
    def __init__(self, pad):
        self.pad = pad

    def __call__(self, rows):
        n = max(len(r["input_ids"]) for r in rows)
        return dict(
            input_ids=torch.tensor([r["input_ids"] + [self.pad] * (n - len(r["input_ids"])) for r in rows]),
            attention_mask=torch.tensor([[1] * len(r["input_ids"]) + [0] * (n - len(r["input_ids"])) for r in rows]),
            labels=torch.tensor([r["labels"] + [-100] * (n - len(r["labels"])) for r in rows]))


def _arguments(gpu, out, **kw):
    cuda = torch.cuda.is_available()
    return TrainingArguments(**{**dict(
        output_dir=str(out), per_device_train_batch_size=gpu.batch, gradient_accumulation_steps=gpu.accumulate,
        learning_rate=1e-4, lr_scheduler_type="cosine", optim="adamw_torch", max_grad_norm=1.0,
        bf16=cuda and gpu.dtype == "bfloat16", fp16=cuda and gpu.dtype == "float16", use_cpu=not cuda,
        gradient_checkpointing=True, gradient_checkpointing_kwargs={"use_reentrant": False},
        train_sampling_strategy="group_by_length", logging_steps=5, report_to="none", remove_unused_columns=False,
        dataloader_pin_memory=cuda, seed=0), **kw})


def measure_speed(model, tok, gpu, rows, out):
    """Seconds per token, from a few real optimizer steps on the longest examples.

    The learning rate is 0, so this leaves the adapter as it was. It also shows early
    whether the longest batches fit in memory.
    """
    long = sorted(rows, key=lambda r: -len(r["input_ids"]))[:gpu.batch * gpu.accumulate]
    def go(steps):
        t = Trainer(model=model, args=_arguments(gpu, Path(out) / "speed", learning_rate=0.0, weight_decay=0.0,
                                                 max_steps=steps, save_strategy="no", logging_strategy="no",
                                                 disable_tqdm=True), train_dataset=long, data_collator=Pad(tok.pad_token_id))
        start = time.time()
        t.train()
        return time.time() - start
    go(1)  # warm-up
    return go(2) / (2 * sum(len(r["input_ids"]) for r in long))


def free_memory(model):
    model.zero_grad(set_to_none=True)
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def fit_batch(model, tok, gpu, rows, out, rep):
    """(settings, seconds per token), with the batch halved until the longest examples fit."""
    while True:
        try:
            return gpu, measure_speed(model, tok, gpu, rows, out)
        except torch.OutOfMemoryError:
            if gpu.batch == 1:
                raise
        gpu = dataclasses.replace(gpu, batch=gpu.batch // 2, accumulate=gpu.accumulate * 2)
        free_memory(model)
        rep.say(f"out of memory, continuing with {gpu.batch} sequences per pass")


class Watch(TrainerCallback):
    def __init__(self, rep, deadline):
        self.rep, self.deadline = rep, deadline

    def on_train_begin(self, args, state, control, **kw):
        self.t0, self.first = time.time(), state.global_step

    def on_log(self, args, state, control, logs=None, **kw):
        if logs and "loss" in logs:
            self.rep.status["losses"].append([state.global_step, round(float(logs["loss"]), 4)])
            left = (time.time() - self.t0) / max(1, state.global_step - self.first) * (state.max_steps - state.global_step)
            self.rep.update(step=state.global_step, steps=state.max_steps, minutes_left=round(left / 60))

    def on_step_end(self, args, state, control, **kw):
        if time.time() > self.deadline and not control.should_training_stop:
            self.rep.say(f"time budget reached at step {state.global_step}")
            control.should_training_stop = control.should_save = True


def train(model, tok, gpu, rows, out, rep, seconds, max_examples=None):
    """Train on as many examples as fit in the given time. Continues from a checkpoint in out."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    start, max_tokens = time.time(), gpu.max_tokens
    enc = [e for e in (data.encode(tok, r, max_tokens) for r in rows[:max_examples]) if e]
    rep.say(f"{len(enc)} of {len(rows[:max_examples])} examples fit in {max_tokens} tokens")
    plan = out / "plan.json"
    if plan.exists():  # a continued run must see the same examples
        p = json.loads(plan.read_text())
        # The checkpoint may come from a larger GPU. Smaller passes with the same number of sequences per
        # step keep the example order and the schedule unchanged.
        count, step = p["examples"], p["batch"] * p["accumulate"]
        batch = min(p["batch"], gpu.batch)
        gpu = dataclasses.replace(gpu, batch=batch, accumulate=step // batch)
    else:
        gpu, speed = fit_batch(model, tok, gpu, enc, out, rep)
        budget, count = (seconds - (time.time() - start)) * 0.9 / speed, 0
        for e in enc:
            budget -= len(e["input_ids"]) * 1.05  # padding
            if budget < 0:
                break
            count += 1
        step = gpu.batch * gpu.accumulate
        count = max(step, min(len(enc), count) // step * step) if len(enc) >= step else len(enc)
        plan.write_text(json.dumps(dict(examples=count, batch=gpu.batch, accumulate=gpu.accumulate)))
        rep.say(f"speed {1 / speed:.0f} tokens/s, so {count} examples fit in {seconds / 3600:.2f} h", force=True)
    enc = enc[:count]
    steps = max(1, len(enc) // (gpu.batch * gpu.accumulate))
    while True:
        args = _arguments(gpu, out, num_train_epochs=1, warmup_steps=max(1, steps // 30), save_strategy="steps",
                          save_steps=max(1, min(50, steps // 4)), save_total_limit=2)
        t = Trainer(model=model, args=args, train_dataset=enc, data_collator=Pad(tok.pad_token_id),
                    callbacks=[Watch(rep, start + seconds)])
        last = get_last_checkpoint(str(out))
        if last:
            rep.say(f"continuing from {Path(last).name}, {gpu.batch} sequences per pass")
        try:
            t.train(resume_from_checkpoint=last)
            break
        except torch.OutOfMemoryError:
            # Without a checkpoint the adapter has already moved, so starting over would not be the same run.
            if gpu.batch == 1 or not last:
                raise
        gpu = dataclasses.replace(gpu, batch=gpu.batch // 2, accumulate=gpu.accumulate * 2)
        del t
        free_memory(model)
        rep.say(f"out of memory, continuing with {gpu.batch} sequences per pass", force=True)
    rep.update(force=True, trained_examples=len(enc), final_step=t.state.global_step)
    return model


def adapter_files(model, out):
    """The adapter in half precision, as {file name: bytes}."""
    from safetensors.torch import load_file, save
    path = Path(out) / "adapter"
    model.save_pretrained(path)
    w = {k: v.half().contiguous() for k, v in load_file(path / "adapter_model.safetensors").items()}
    return {"adapter_model.safetensors": save(w, metadata={"format": "pt"}),
            "adapter_config.json": (path / "adapter_config.json").read_bytes()}


def summary(before, after):
    rows = [("Held-out designs correct", *(f"{r['held_out_correct']}/{r['held_out']}" for r in (before, after)))]
    for n in before["modules"]:
        a, b = before["modules"][n], after["modules"][n]
        rows.append((f"{n} cut off", f"{a.get('cut', '?')}/{a['tries']}", f"{b.get('cut', '?')}/{b['tries']}"))
        rows.append((f"{n} correct", f"{a['correct']}/{a['tries']}", f"{b['correct']}/{b['tries']}"))
        rows.append((f"{n} mean test score", f"{a['mean_correctness']:.2f}", f"{b['mean_correctness']:.2f}"))
    return "\n".join(f"{a:28}{b:>10}{c:>10}" for a, b, c in [("", "before", "after"), *rows])
