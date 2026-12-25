"""Runs on a Kaggle T4 x2 machine: answers a batch of prompts and writes replies.json."""
import glob
import json
import subprocess
import sys
import time

JOB = json.loads(r'''__JOB__''')
T0 = time.time()
LOG = {"engine": None, "seconds": {}}


def mark(name):
    LOG["seconds"][name] = round(time.time() - T0)
    print(name, LOG["seconds"][name], flush=True)


def model_dir():
    hits = glob.glob("/kaggle/input/**/config.json", recursive=True)
    if len(hits) != 1:
        raise SystemExit(f"expected one model, found {hits}")
    return hits[0].rsplit("/", 1)[0]


def with_vllm(path):
    r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "vllm"], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr[-2000:])
    mark("installed")
    code = """
import json, sys
from vllm import LLM, SamplingParams
from transformers import AutoTokenizer
job, path = json.load(open('job.json')), sys.argv[1]
tok = AutoTokenizer.from_pretrained(path)
llm = LLM(model=path, tensor_parallel_size=2, dtype='half', max_model_len=job['context'],
          gpu_memory_utilization=0.9, seed=job['seed'])
prompts = [tok.apply_chat_template(r['messages'], tokenize=False, add_generation_prompt=True) for r in job['requests']]
params = [SamplingParams(n=r['n'], temperature=r['temperature'], top_p=0.95, max_tokens=r['max_tokens'])
          for r in job['requests']]
out = llm.generate(prompts, params)
json.dump({r['id']: [c.text for c in o.outputs] for r, o in zip(job['requests'], out)}, open('texts.json', 'w'))
"""
    open("run_vllm.py", "w").write(code)
    subprocess.run([sys.executable, "run_vllm.py", path], check=True)
    return json.load(open("texts.json"))


def with_transformers(path):
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer
    tok = AutoTokenizer.from_pretrained(path, padding_side="left")
    model = AutoModelForCausalLM.from_pretrained(path, torch_dtype=torch.float16, device_map="auto")
    mark("loaded")
    out = {}
    for r in JOB["requests"]:
        text = tok.apply_chat_template(r["messages"], tokenize=False, add_generation_prompt=True)
        ids = tok(text, return_tensors="pt").to("cuda:0")
        texts = []
        while len(texts) < r["n"]:
            n = min(8, r["n"] - len(texts))
            g = model.generate(**ids, do_sample=True, temperature=r["temperature"], top_p=0.95,
                               max_new_tokens=r["max_tokens"], num_return_sequences=n)
            texts += tok.batch_decode(g[:, ids["input_ids"].shape[1]:], skip_special_tokens=True)
        out[r["id"]] = texts
    return out


json.dump(JOB, open("job.json", "w"))
path = model_dir()
try:
    texts = with_vllm(path)
    LOG["engine"] = "vllm"
except Exception as e:  # noqa: BLE001 - any vLLM problem falls back to the slower engine
    LOG["vllm_error"] = repr(e)[:2000]
    print("vLLM failed, using transformers:", LOG["vllm_error"], flush=True)
    texts = with_transformers(path)
    LOG["engine"] = "transformers"
mark("done")
json.dump({"job": JOB["id"], "texts": texts, "log": LOG}, open("replies.json", "w"))
