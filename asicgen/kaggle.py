"""Batch inference on Kaggle GPUs through a private script kernel."""
import base64
import fcntl
import functools
import hashlib
import json
import lzma
import os
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

CODER_7B = "qwen-lm/qwen2.5-coder/transformers/7b-instruct/1"
CODER_32B = "qwen-lm/qwen2.5-coder/transformers/32b-instruct-awq/1"
WORKER = Path(__file__).parent / "worker" / "main.py"
LLAMA = Path(__file__).parent / "worker" / "llama.py"
KERNEL = "asicgen-worker"
OWNER = Path(__file__).parent.parent / ".cache" / "kaggle_owner"
GATE = OWNER.parent / "kaggle_gate"     # when the next request may go out
SPACING_S, REFUSED_S = 25, 150           # Kaggle asked for 105 s after a refusal


def request(id, messages, n=1, temperature=0.8, max_tokens=2500):
    return dict(id=id, messages=messages, n=n, temperature=temperature, max_tokens=max_tokens)


class RateLimited(RuntimeError):
    pass


def _turn(pause=0.0, gate=None):
    """Wait until this process may call Kaggle. All processes share one gate, because Kaggle limits them together.
    With a pause, nobody calls for that many seconds."""
    gate = gate or GATE
    gate.parent.mkdir(exist_ok=True)
    with open(gate, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        free = float(f.read() or 0)
        if pause:
            free = max(free, time.time() + pause)
        else:
            time.sleep(min(REFUSED_S, max(0.0, free - time.time())))
            free = time.time() + SPACING_S
        f.seek(0)
        f.truncate()
        f.write(str(free))


def _cli(*args, timeout=180):
    _turn()
    # In the cloud session the proxy supplies the real credential.
    env = {"KAGGLE_USERNAME": "proxy", "KAGGLE_KEY": "0" * 32, **os.environ}
    r = subprocess.run(["kaggle", *args], capture_output=True, text=True, timeout=timeout, env=env)
    if r.returncode:
        text = r.stdout + r.stderr
        kind = RateLimited if "429" in text or "rate limited" in text else RuntimeError
        if kind is RateLimited:
            _turn(REFUSED_S)
        raise kind(f"kaggle {' '.join(args[:2])}: {text[-1500:]}")
    return r.stdout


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

    A new job replaces one running in the same kernel, so parallel runs need their own.
    adapter is {"url": release download address, "sha256": {file name: hash}}.
    """
    _push(_script(WORKER, dict(id=job_id, model=model, requests=requests, context=context, seed=seed, adapter=adapter)),
          kernel, limit_s, [model])
    return kernel  # without the account name, since run state is committed


def submit_gguf(job_id, repo, revision, files, requests, template, kernel, context=16384, slots=8, seed=0, limit_s=10800,
                keep_reasoning=False, adapters=None):
    """Like submit, for a GGUF model on Hugging Face at a fixed revision. Requests are answered in order until time is up.

    adapters is {"kernel": name, "names": [...]} for LoRA files NAME.gguf in that kernel's output. A request picks one with
    its "adapter" field, and one without that field is answered by the plain model.
    """
    _push(_packed(LLAMA, dict(id=job_id, repo=repo, revision=revision, files=files, requests=requests, template=template,
                      context=context, slots=slots, seed=seed, deadline_s=limit_s - 600, keep_reasoning=keep_reasoning,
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
    job = json.dumps(job)
    if "'''" in job:
        raise ValueError("prompt contains a triple quote")
    return worker.read_text().replace("__JOB__", job)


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


def status(ref):
    return _cli("kernels", "status", _full(ref)).strip()


def fetch(ref, job_id):
    """Replies of a finished job. Fails if the kernel's output belongs to another job."""
    with tempfile.TemporaryDirectory() as td:
        for nap in (300, 900, 0):         # quick retries only extend the limit
            try:
                _cli("kernels", "output", _full(ref), "-p", td, timeout=600)
                break
            except RateLimited:
                if not nap:
                    raise
                time.sleep(nap)
        path = Path(td, "replies.json")
        if not path.exists():
            logs = "".join(p.read_text(errors="replace")[-3000:] for p in Path(td).glob("*.log"))
            raise RuntimeError("job wrote no replies\n" + logs)
        d = json.loads(path.read_text())
    if d["job"] != job_id:
        raise RuntimeError(f"output is from job {d['job']}, not {job_id}")
    return d


def wait(ref, job_id, poll_s=120, limit_s=7200):
    """Poll until the job ends. The job keeps running if this process stops."""
    end, misses = time.time() + limit_s, 0
    while time.time() < end:
        try:
            s, misses = status(ref).lower(), 0
        except (RuntimeError, subprocess.TimeoutExpired):
            misses += 1
            if misses > 8:
                raise
            time.sleep(poll_s * misses)
            continue
        if "complete" in s:
            return fetch(ref, job_id)
        if "error" in s or "cancel" in s:
            try:
                return fetch(ref, job_id)
            except RuntimeError as e:
                raise RuntimeError(f"{s}\n{e}") from e
        time.sleep(poll_s)
    raise TimeoutError(f"{ref} still running")
