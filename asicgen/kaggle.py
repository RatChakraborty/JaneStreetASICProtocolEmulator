"""Batch inference on Kaggle GPUs through a private script kernel."""
import base64
import fcntl
import functools
import hashlib
import http.client
import json
import lzma
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

CODER_7B = "qwen-lm/qwen2.5-coder/transformers/7b-instruct/1"
CODER_32B = "qwen-lm/qwen2.5-coder/transformers/32b-instruct-awq/1"
# Newer models that run on llama.cpp. Agents name them like the models above.
MODELS = {
    "qwen4-35b": dict(repo="unsloth/Qwen4-35B-A3B-GGUF", revision="3260a77d6f04ad2a5b227b1915b6a1d148140fad",
                      files=["UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf",
                             "UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf"], template={"reasoning_effort": "high"}),
    "qwen3.8-27b": dict(repo="unsloth/Qwen3.8-27B-GGUF", revision="4af51b3542f775b0a8e4b310bfb3f17e01c306c9",
                        files=["Qwen3.8-27B-UD-Q4_K_M.gguf"], template={"reasoning_effort": "medium"}),
}
REASONING = 20000                       # tokens that these models may use before they have to answer; 12000 were too few
WORKER = Path(__file__).parent / "worker" / "main.py"
LLAMA = Path(__file__).parent / "worker" / "llama.py"
KERNEL = "asicgen-worker"
OWNER = Path(__file__).parent.parent / ".cache" / "kaggle_owner"
GATES = OWNER.parent                 # when the next request of each kind may go out
SPACING_S, REFUSED_S = 25, 150
LIMITED_S = 300                         # pause before a refused output is asked for again
BLIND_S = 2400                          # ask for the output anyway after this long without a state
PUSH_SPACING_S = 240                    # waiting runs only find out that no GPU is free

# No connection, an answer that ends too early, and an answer that is not JSON. All of them may be gone at the next try.
BROKEN = (OSError, http.client.HTTPException, ValueError)


def request(id, messages, n=1, temperature=0.8, max_tokens=2500):
    return dict(id=id, messages=messages, n=n, temperature=temperature, max_tokens=max_tokens)


class RateLimited(RuntimeError):
    pass


class NotReady(RuntimeError):
    pass


def _turn(kind, pause=0.0, wait=True):
    """Wait until this process may send this kind of request. All processes share the gate, because Kaggle limits
    them together, and each kind has its own limit. With a pause, nobody sends this kind for that many seconds."""
    GATES.mkdir(exist_ok=True)
    with open(GATES / f"kaggle_{kind}", "a+") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise RateLimited(f"kaggle {kind}: another process is waiting for its turn") from None
        f.seek(0)
        free = float(f.read() or 0)
        left = max(0.0, free - time.time())
        if pause:
            free = max(free, time.time() + pause)
        elif left and not wait:
            raise RateLimited(f"kaggle {kind}: not yet")
        else:
            time.sleep(left)
            free = time.time() + (PUSH_SPACING_S if kind == "push" else SPACING_S)
        f.seek(0)
        f.truncate()
        f.write(str(free))


def _cli(*args, timeout=180):
    _turn(args[1])
    # In the cloud session the proxy supplies the real credential.
    env = {"KAGGLE_USERNAME": "proxy", "KAGGLE_KEY": "0" * 32, **os.environ}
    r = subprocess.run(["kaggle", *args], capture_output=True, text=True, timeout=timeout, env=env)
    if r.returncode:
        text = r.stdout + r.stderr
        kind = RateLimited if "429" in text or "rate limited" in text else RuntimeError
        if kind is RateLimited:
            _turn(args[1], pause=REFUSED_S)
        raise kind(f"kaggle {' '.join(args[:2])}: {text[-1500:]}")
    return r.stdout


def _seconds(retry_after):
    """The pause that Kaggle names. The header may also hold a date, or be missing."""
    return int(retry_after) if (retry_after or "").isdecimal() else REFUSED_S


def _call(method, **body):
    """One request to Kaggle's kernel service. The command line tool repeats refused requests up to ten times, which keeps
    the limit in force, so everything that is polled goes out here, once."""
    _turn(method, wait=method != "GetKernelSessionStatus")
    key = f"{os.environ.get('KAGGLE_USERNAME', 'proxy')}:{os.environ.get('KAGGLE_KEY', '0' * 32)}"
    q = urllib.request.Request(f"https://api.kaggle.com/v1/kernels.KernelsApiService/{method}", json.dumps(body).encode(), {
        "Content-Type": "application/json", "Authorization": "Basic " + base64.b64encode(key.encode()).decode()})
    try:
        return json.load(urllib.request.urlopen(q, timeout=120))
    except urllib.error.HTTPError as e:
        if e.code == 429:
            print(f"{time.strftime('%X')} kaggle {method}: 429, retry after {e.headers.get('Retry-After')}, {e.read()[:300]}", file=sys.stderr, flush=True)
            _turn(method, pause=_seconds(e.headers.get("Retry-After")) + 5)
            raise RateLimited(f"kaggle {method}: 429") from e
        raise RuntimeError(f"kaggle {method}: {e.code} {e.read()[-500:]}") from e
    except BROKEN as e:
        raise RuntimeError(f"kaggle {method}: {e!r}") from e


@functools.cache
def owner():
    """Account name, from KAGGLE_OWNER or the account's own kernels."""
    if os.environ.get("KAGGLE_OWNER"):
        return os.environ["KAGGLE_OWNER"]
    if OWNER.exists():  # one request less per step, since Kaggle limits their rate
        return OWNER.read_text().strip()
    for line in _cli("kernels", "list", "--mine", "--csv").splitlines():
        if "/" in line.split(",")[0]:
            OWNER.parent.mkdir(exist_ok=True)
            OWNER.write_text(line.split("/")[0])
            return line.split("/")[0]
    raise RuntimeError("set KAGGLE_OWNER")


def _full(ref):
    return ref if "/" in ref else f"{owner()}/{ref}"


def submit(job_id, model, requests, context=8192, seed=0, limit_s=5400, kernel=KERNEL, adapter=None):
    """Start a job. Kaggle stops it after limit_s, which bounds the GPU hours used.

    A new job in the same kernel hides the one before, which still runs and keeps its place, so parallel runs need their own.
    adapter is {"url": release download address, "sha256": {file name: hash}}.
    A model from MODELS gets the same prompts and as many samples as the others, but room to reason first, the temperature
    that its makers recommend, and a kernel of its own.
    """
    if model in MODELS:
        if adapter:
            raise ValueError("adapters for this model go through submit_gguf")
        m = MODELS[model]
        rows = [dict(r, n=1, temperature=1.0, max_tokens=r["max_tokens"] + REASONING)
                for i in range(max(r["n"] for r in requests)) for r in requests if i < r["n"]]
        need = max(r["max_tokens"] + sum(len(x["content"]) for x in r["messages"]) // 2 for r in rows)
        need = max(16384, (need // 1024 + 1) * 1024)
        return submit_gguf(job_id, m["repo"], m["revision"], m["files"], rows, m["template"], kernel + "-q4", context=need,
                           slots=max(2, 131072 // need), seed=seed, limit_s=21600, thinking=REASONING)
    _push(_script(WORKER, dict(id=job_id, model=model, requests=requests, context=context, seed=seed, adapter=adapter)),
          kernel, limit_s, [model])
    return kernel  # without the account name, since run state is committed


def submit_gguf(job_id, repo, revision, files, requests, template, kernel, context=16384, slots=8, seed=0, limit_s=10800,
                keep_reasoning=False, adapters=None, thinking=None):
    """Like submit, for a GGUF model on Hugging Face at a fixed revision. Requests are answered in order until time is up.

    adapters is {"kernel": name, "names": [...]} for LoRA files NAME.gguf in that kernel's output. A request picks one with
    its "adapter" field, and one without that field is answered by the plain model. thinking limits the tokens of reasoning,
    after which the model has to answer.
    """
    _push(_packed(LLAMA, dict(id=job_id, repo=repo, revision=revision, files=files, requests=requests, template=template,
                      context=context, slots=slots, seed=seed, deadline_s=limit_s - 600, keep_reasoning=keep_reasoning, thinking=thinking,
                      adapters=adapters["names"] if adapters else [])), kernel, limit_s, [],
          [_full(adapters["kernel"])] if adapters else [])
    return kernel


def push_packed(worker, job, kernel, limit_s):
    _push(_packed(WORKER.parent / worker, job), kernel, limit_s, [])


def _packed(worker, job):
    """A worker script with its job inside, compressed because Kaggle refuses scripts over 1 MB."""
    data = base64.b85encode(lzma.compress(json.dumps(job).encode())).decode()
    script = worker.read_text().replace("__JOB__", data)
    if len(script) > 1_000_000:
        raise ValueError(f"the job is too large: {len(script)} bytes")
    return script


def _script(worker, job):
    """A worker script with its job as JSON between triple single quotes, so no two of them may follow each other in it."""
    return worker.read_text().replace("__JOB__", json.dumps(job).replace("''", r"'\u0027"))


def _push(script, kernel, limit_s, models, kernels=()):
    ref = _full(kernel)
    with tempfile.TemporaryDirectory() as td:
        Path(td, "main.py").write_text(script)
        Path(td, "kernel-metadata.json").write_text(json.dumps(dict(
            id=ref, title=kernel, code_file="main.py", language="python", kernel_type="script",
            is_private=True, enable_gpu=True, enable_internet=True, model_sources=models,
            dataset_sources=[], competition_sources=[], kernel_sources=list(kernels))))
        out = _cli("kernels", "push", "-p", td, "-t", str(limit_s), "--accelerator", "NvidiaTeslaT4")
    if "error" in out.lower():
        raise RuntimeError(out)


def release_adapter(tag, repo="RatChakraborty/JaneStreetASICProtocolEmulator"):
    """Address and hashes of a published adapter, so a run always uses the same weights."""
    url = f"https://github.com/{repo}/releases/download/{tag}"
    return dict(url=url, sha256={n: hashlib.sha256(urllib.request.urlopen(f"{url}/{n}", timeout=300).read()).hexdigest()
                                 for n in ("adapter_model.safetensors", "adapter_config.json")})


def _name(ref):
    """A ref may name an older version of a kernel, as in "asicgen-verifier@v9"."""
    ref, _, version = ref.partition("@")
    user, slug = _full(ref).split("/")
    return dict(userName=user, kernelSlug=slug, **({"versionLabel": version} if version else {}))


def status(ref):
    return _call("GetKernelSessionStatus", **_name(ref)).get("status", "QUEUED")    # the first state is left out


def _replies(ref, job_id):
    """Replies of a finished job. NotReady if there are none or they belong to another job."""
    d = _call("ListKernelSessionOutput", **_name(ref))
    log = str(d.get("log") or "")[-3000:]
    url = next((f["url"] for f in d.get("files") or [] if f["fileName"] == "replies.json"), None)
    if not url:
        raise NotReady("job wrote no replies\n" + log)
    try:
        d = json.load(urllib.request.urlopen(url, timeout=300))
    except BROKEN as e:
        raise RuntimeError(f"replies of {ref}: {e!r}") from e
    if d["job"] != job_id:
        raise NotReady(f"output is from job {d['job']}, not {job_id}")
    return d


def wait(ref, job_id, poll_s=240, limit_s=7200):
    """Poll until the job ends. The job keeps running if this process stops.
    The output is only asked for when the job has ended, or when Kaggle has not told its state for BLIND_S, because
    each request counts towards a limit that finished jobs need."""
    end, misses, told, s = time.time() + limit_s, 0, time.time(), ""
    while time.time() < end:
        if "complete" not in s:               # an ended job stays ended, so its state is asked for only once
            try:
                s, told = status(ref).lower(), time.time()
            except (RuntimeError, subprocess.TimeoutExpired):
                s = ""
        if not s and time.time() - told < BLIND_S:
            time.sleep(poll_s)
            continue
        if "running" not in s and "queued" not in s:
            try:
                return _replies(ref, job_id)
            except RateLimited:               # Kaggle answers again at some point, so this is no failure
                time.sleep(LIMITED_S)         # longer than the time that Kaggle names, since a request a minute got nothing either
                continue
            except NotReady as e:
                if "error" in s or "cancel" in s or "complete" in s:
                    raise RuntimeError(f"{s}\n{e}") from e
                misses = 0
            except (RuntimeError, subprocess.TimeoutExpired):
                misses += 1
                if misses > 8:
                    raise
        time.sleep(poll_s * max(1, misses))
    raise TimeoutError(f"{ref} still running")
