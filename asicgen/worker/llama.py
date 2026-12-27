"""Runs on a Kaggle T4 x2 machine: answers prompts with a GGUF model on llama.cpp and writes replies.json.

Prompts are answered in the order given until the time is up, so a slow model still answers the first ones.
"""
import base64
import json
import lzma
import os
import re
import subprocess
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

JOB = json.loads(lzma.decompress(base64.b85decode("__JOB__")))
T0 = time.time()
LOG = {"engine": "llama.cpp", "seconds": {}, "notes": []}
OUT = {}
BIN, WORK = "/tmp/llama", "/tmp/models"
PORT = 8099
ADAPTERS = JOB.get("adapters") or []


def mark(name):
    LOG["seconds"][name] = round(time.time() - T0)
    print(name, LOG["seconds"][name], flush=True)


def note(text):
    LOG["notes"].append(text[-3000:])
    print(text[-3000:], flush=True)


def save():
    json.dump({"job": JOB["id"], "texts": {k: [r["text"] for r in v] for k, v in list(OUT.items())},
               "info": {k: [{a: b for a, b in r.items() if a != "text"} for r in v] for k, v in list(OUT.items())},
               "log": LOG}, open("replies.tmp", "w"))
    os.replace("replies.tmp", "replies.json")


def sh(cmd, **kw):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, **kw)


def get(url, path):
    subprocess.run(["curl", "-fsSL", "--retry", "5", "-C", "-", "-o", path, url], check=True)


def server_binary():
    """The official CUDA build of a recent release, or the same version compiled here."""
    rows = json.load(urllib.request.urlopen("https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=10", timeout=60))
    tag = next(r["tag_name"] for r in rows if re.fullmatch(r"b\d+", r["tag_name"]) and r["assets"])
    assets = {a["name"]: a["browser_download_url"] for r in rows if r["tag_name"] == tag for a in r["assets"]}
    LOG["llama_cpp"] = tag
    os.makedirs(BIN, exist_ok=True)
    cuda = [n for n in assets if "ubuntu-cuda-12" in n and n.endswith("x64.tar.gz")]
    note(f"{tag}: {cuda}")
    for n in cuda:
        get(assets[n], f"/tmp/{n}")
        sh(f"tar xzf /tmp/{n} -C {BIN}")
    found = sh(f"find {BIN} -name llama-server -type f").stdout.split()
    if found:
        os.environ["LD_LIBRARY_PATH"] = ":".join([*{os.path.dirname(x) for x in sh(f"find {BIN} -name '*.so*'").stdout.split()},
                                                  os.environ.get("LD_LIBRARY_PATH", "")])
        r = sh(f"{found[0]} --list-devices")
        note(r.stdout + r.stderr)
        if r.returncode == 0 and "CUDA1" in r.stdout + r.stderr:
            return found[0]
    note("compiling llama.cpp")
    r = sh(f"git clone -q --depth 1 -b {tag} https://github.com/ggml-org/llama.cpp /tmp/src && cd /tmp/src && cmake -B build "
           "-DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=75 -DCMAKE_BUILD_TYPE=Release -DLLAMA_BUILD_TESTS=OFF "
           "&& cmake --build build -j 4 --target llama-server")
    if r.returncode:
        raise RuntimeError(r.stdout[-1500:] + r.stderr[-1500:])
    return "/tmp/src/build/bin/llama-server"


def start(binary, model):
    """Start the server, with less parallel work if the memory is too small."""
    # At the limit the model is made to stop reasoning and to answer. Otherwise a long thought ends without any answer.
    think = ["--reasoning-budget", str(JOB["thinking"]), "--reasoning-budget-message",
             "\n\nI have to stop here and write the best complete answer that I have.\n"] if JOB.get("thinking") else []
    for slots in (JOB["slots"], JOB["slots"] // 2, 1):
        log = open("server.log", "w")
        p = subprocess.Popen([binary, "-m", model, "-c", str(slots * JOB["context"]), "-np", str(slots), "--jinja", *think,
                              "--port", str(PORT), "--seed", str(JOB["seed"]),
                              *(["--lora", ",".join(lora_files()), "--lora-init-without-apply"] if ADAPTERS else [])], stdout=log, stderr=subprocess.STDOUT)
        end = time.time() + 1500
        while time.time() < end and p.poll() is None:
            try:
                if urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=5).status == 200:
                    LOG["slots"] = slots
                    return p, slots
            except OSError:
                time.sleep(5)
        p.kill()
        note(f"{slots} slots failed: " + open("server.log", errors="replace").read()[-2500:])
    raise RuntimeError("the model does not start")


def lora_files():
    """The adapters come from the output of the training kernel, which Kaggle mounts under /kaggle/input."""
    found = {n: sh(f"find /kaggle/input -name '{n}.gguf'").stdout.split() for n in ADAPTERS}
    if not all(found.values()):
        raise RuntimeError(f"missing adapters: {found}")
    return [found[n][0] for n in ADAPTERS]


def ask(item):
    """One answer. Nothing is recorded for an answer that the deadline cuts off."""
    r = item
    left = JOB["deadline_s"] - (time.time() - T0)
    if left < 120:
        return
    body = dict(messages=r["messages"], temperature=r["temperature"], top_p=0.95, top_k=20, min_p=0.0,
                max_tokens=r["max_tokens"], chat_template_kwargs=JOB["template"])
    if ADAPTERS:                          # every scale is given, because an empty list means all adapters at full strength
        body["lora"] = [dict(id=i, scale=float(n == r.get("adapter"))) for i, n in enumerate(ADAPTERS)]
    t = time.time()
    try:
        q = urllib.request.Request(f"http://127.0.0.1:{PORT}/v1/chat/completions", json.dumps(body).encode(),
                                   {"Content-Type": "application/json"})
        d = json.load(urllib.request.urlopen(q, timeout=left))
    except Exception as e:  # noqa: BLE001 - one lost answer must not end the job
        note(f"{r['id']}: {e!r}")
        return
    c = d["choices"][0]
    with LOCK:
        OUT.setdefault(r["id"], []).append(dict(
            text=c["message"].get("content") or "", finish=c["finish_reason"], tokens=d["usage"]["completion_tokens"],
            thinking=len(c["message"].get("reasoning_content") or ""),
            reasoning=(c["message"].get("reasoning_content") or "") if JOB.get("keep_reasoning") else "", seconds=round(time.time() - t)))
        n = sum(map(len, OUT.values()))
        if n % 5 == 0:
            tokens = sum(x["tokens"] for v in OUT.values() for x in v)
            LOG["tokens_per_second"] = round(tokens / (time.time() - LOG["ready"]), 1)
            print(n, "answers", LOG["tokens_per_second"], "tokens/s", flush=True)
            save()


LOCK = threading.Lock()
save()
try:
    binary = server_binary()
    mark("engine")
    os.makedirs(WORK, exist_ok=True)
    note(sh("df -h /tmp /kaggle/working | cat; free -g; nvidia-smi --query-gpu=name,memory.total --format=csv").stdout)
    for f in JOB["files"]:
        get(f"https://huggingface.co/{JOB['repo']}/resolve/{JOB['revision']}/{f}", f"{WORK}/{f.rsplit('/', 1)[-1]}")
    mark("downloaded")
    process, slots = start(binary, f"{WORK}/{JOB['files'][0].rsplit('/', 1)[-1]}")
    mark("started")
    note(sh("nvidia-smi --query-gpu=memory.used --format=csv; free -g").stdout)
    LOG["ready"] = time.time()
    with ThreadPoolExecutor(slots) as ex:
        list(ex.map(ask, JOB["requests"]))
    process.kill()
except Exception as e:  # noqa: BLE001 - the log has to reach us
    note("failed: " + repr(e))
    LOG["error"] = repr(e)[-2000:]
LOG["server"] = "\n".join(x for x in open("server.log", errors="replace").read().splitlines()
                          if re.search(r"offload|buffer size|fit|error", x))[-4000:] if os.path.exists("server.log") else ""
mark("done")
save()
