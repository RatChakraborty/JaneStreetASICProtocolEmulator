"""Commits in the name of the person who runs an experiment.

    python tools/contributor.py setup [--login NAME] [--everywhere]     take the name from the person's own GitHub login
    python tools/contributor.py show

setup writes the name to .claude/settings.local.json, which Git ignores and which wins over the repository's own settings, so Claude Code
also commits as this person and adds no line about itself. --everywhere writes the same to ~/.claude/settings.json.
"""
import argparse
import json
import os
import re
import subprocess
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OWNER = "RatChakraborty"
AI = re.compile(r"claude|anthropic|copilot|codex|openai|\[bot\]|co-authored-by|generated (with|by)", re.I)


def git(*args, root=ROOT, env=None):
    return subprocess.run(["git", *args], capture_output=True, text=True, cwd=root, env=env, timeout=300)


def lookup(login=None):
    """(login, id) of the signed-in GitHub account, or of the given name."""
    r = subprocess.run(["gh", "api", f"users/{login}" if login else "user"], capture_output=True, text=True, timeout=60) if _has("gh") else None
    if r and r.returncode == 0:
        d = json.loads(r.stdout)
    elif login:
        try:
            d = json.load(urllib.request.urlopen(f"https://api.github.com/users/{login}", timeout=60))
        except OSError as e:
            raise SystemExit(f"GitHub does not tell who {login} is: {e}") from None
    else:
        raise SystemExit("Not signed in to GitHub here. Run `gh auth login`, or give --login YOUR_GITHUB_NAME")
    if d.get("type", "User") != "User" or AI.search(d["login"]) or d["login"].lower() == OWNER.lower():
        raise SystemExit(f"{d['login']} is not the account of a teammate")
    return d["login"], d["id"]


def _has(program):
    import shutil
    return shutil.which(program) is not None


def merge(path, name, email):
    """Add the name to a Claude Code settings file and leave everything else in it alone."""
    d = json.loads(path.read_text()) if path.exists() else {}
    d["attribution"] = {**d.get("attribution", {}), "commit": "", "pr": ""}
    d["env"] = {**d.get("env", {}), "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(d, indent=2) + "\n")


def setup(login=None, everywhere=False, root=ROOT, home=None):
    name, number = lookup(login)
    email = f"{number}+{name}@users.noreply.github.com"      # GitHub links this address to the account without showing a private one
    merge(Path(root) / ".claude" / "settings.local.json", name, email)
    if everywhere:
        merge(Path(home or Path.home()) / ".claude" / "settings.json", name, email)
    return name, email


def who(root=ROOT):
    f = Path(root) / ".claude" / "settings.local.json"
    env = json.loads(f.read_text()).get("env", {}) if f.exists() else {}
    name, email = env.get("GIT_AUTHOR_NAME"), env.get("GIT_AUTHOR_EMAIL")
    if not name or not email or AI.search(name + email) or name == OWNER:
        raise SystemExit("Run `python tools/contributor.py setup` first, so that commits carry your name")
    return name, email


def switch(branch, root=ROOT):
    """Go to the person's own branch, and take over what an earlier session pushed there."""
    if git("branch", "--show-current", root=root).stdout.strip() == branch:
        return
    there = git("fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}", root=root).returncode == 0
    here = git("rev-parse", "-q", "--verify", f"refs/heads/{branch}", root=root).returncode == 0
    r = git("switch", *([branch] if here else ["-c", branch, *([f"origin/{branch}"] if there else [])]), root=root)
    if r.returncode:
        raise SystemExit("cannot switch branches: " + r.stderr[-500:])


def publish(paths, message, branch, root=ROOT, pause=20):
    """Commit these paths as the person and push them. Returns what happened. A failed push loses nothing: the next one takes it along."""
    name, email = who(root)
    if AI.search(message):
        raise ValueError("the message names an AI tool")
    if git("branch", "--show-current", root=root).stdout.strip() != branch:
        return f"NOT SAVED ON GITHUB: this checkout is not on {branch}"
    env = {**os.environ, "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email}
    git("add", "--", *paths, root=root)
    if git("diff", "--cached", "--quiet", "--", *paths, root=root).returncode:
        r = git("commit", "-q", "-m", message, "--", *paths, root=root, env=env)
        if r.returncode:
            return "NOT SAVED ON GITHUB: " + (r.stderr or r.stdout)[-400:]
        got = git("log", "-1", "--format=%an|%ae|%cn|%ce", root=root).stdout.strip()
        if got != f"{name}|{email}|{name}|{email}" or AI.search(git("log", "-1", "--format=%B", root=root).stdout):
            return f"NOT PUSHED: the last commit has the wrong name or text ({got})"
    for i in range(3):
        r = git("push", "-q", "origin", f"HEAD:refs/heads/{branch}", root=root)
        if r.returncode == 0:
            return f"saved on GitHub as {name}, branch {branch}"
        time.sleep(pause * i)
    return "NOT PUSHED YET, will try again after the next step: " + r.stderr[-300:].strip()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["setup", "show"])
    ap.add_argument("--login")
    ap.add_argument("--everywhere", action="store_true")
    a = ap.parse_args()
    print("Commits will be made by {} <{}>".format(*(setup(a.login, a.everywhere) if a.action == "setup" else who())))
