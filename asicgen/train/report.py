"""Publishes a run's progress and adapter to GitHub, where the controller can read them.

Status goes to RUN/status.json on the training-results branch. The adapter becomes a
release asset. The repository is public, so both are public. The token stays in memory.
"""
import base64
import json
import time
import traceback
import urllib.error
import urllib.request

BRANCH = "training-results"


class GitHub:
    def __init__(self, repo, token, api="https://api.github.com"):
        self.repo, self._token, self.api = repo, token, api

    def __repr__(self):
        return f"GitHub({self.repo})"

    def call(self, method, url, body=None, raw=None):
        if not url.startswith("https://"):  # a path inside the repository, "" for the repository itself
            url = f"{self.api}/repos/{self.repo}{url}"
        data = raw if raw is not None else json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data, method=method, headers={
            "Authorization": f"Bearer {self._token}", "Accept": "application/vnd.github+json",
            "Content-Type": "application/octet-stream" if raw is not None else "application/json",
            "User-Agent": "asicgen"})
        with urllib.request.urlopen(req, timeout=600 if raw is not None else 60) as r:
            text = r.read()
        return json.loads(text) if text else None

    def find(self, url):
        try:
            return self.call("GET", url)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    def branch(self, name):
        if self.find(f"/git/ref/heads/{name}"):
            return
        base = self.call("GET", "")["default_branch"]
        sha = self.call("GET", f"/git/ref/heads/{base}")["object"]["sha"]
        self.call("POST", "/git/refs", dict(ref=f"refs/heads/{name}", sha=sha))

    def put(self, path, text, message, branch=BRANCH):
        old = self.find(f"/contents/{path}?ref={branch}")
        body = dict(message=message, branch=branch, content=base64.b64encode(text.encode()).decode())
        self.call("PUT", f"/contents/{path}", body | ({"sha": old["sha"]} if old else {}))

    def release(self, tag, notes, files):
        r = self.find(f"/releases/tags/{tag}") or self.call("POST", "/releases", dict(
            tag_name=tag, target_commitish=BRANCH, name=tag, body=notes, prerelease=True))
        have = {a["name"]: a["id"] for a in r.get("assets", [])}
        for name, data in files.items():
            if name in have:
                self.call("DELETE", f"/releases/assets/{have[name]}")
            self.call("POST", r["upload_url"].split("{")[0] + f"?name={name}", raw=data)
        return r["html_url"]


class Reporter:
    """Keeps one status document and publishes it at most every `every` seconds."""

    def __init__(self, run, github, every=600):
        self.run, self.github, self.every, self.sent = run, github, every, 0.0
        self.status = dict(run=run, stage="starting", started=self._now(), stages=[], losses=[], log=[])

    @staticmethod
    def _now():
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def update(self, force=False, **fields):
        self.status.update(fields, updated=self._now())
        if force or time.time() - self.sent > self.every:
            self.publish()

    def say(self, text, force=False):
        print(text, flush=True)
        self.status["log"] = (self.status["log"] + [f"{self._now()} {text}"])[-60:]
        self.update(force)

    def publish(self):
        """A failed upload must not stop training, so it only prints."""
        if not self.github:
            return
        try:
            self.github.put(f"{self.run}/status.json", json.dumps(self.status, indent=1) + "\n",
                            f"{self.run}: {self.status['stage']}")
            self.sent = time.time()
        except OSError as e:
            print(f"status upload failed, training continues: {e}", flush=True)

    def file(self, name, text):
        """One more file next to the status. A failed upload only prints."""
        if not self.github:
            return
        try:
            self.github.put(f"{self.run}/{name}", text + "\n", f"{self.run}: {name}")
        except OSError as e:
            print(f"{name} upload failed: {e}", flush=True)

    def stage(self, name):
        return _Stage(self, name)


class _Stage:
    def __init__(self, rep, name):
        self.rep, self.name = rep, name

    def __enter__(self):
        self.t = time.time()
        self.rep.update(force=True, stage=self.name)

    def __exit__(self, kind, e, tb):
        took = round(time.time() - self.t)
        self.rep.status["stages"].append(dict(name=self.name, seconds=took, ok=kind is None))
        if kind is None:
            self.rep.say(f"{self.name} finished in {took} s", force=True)
        else:
            text = "".join(traceback.format_exception(kind, e, tb))[-4000:]
            self.rep.update(force=True, stage=f"{self.name} FAILED", error=text)
