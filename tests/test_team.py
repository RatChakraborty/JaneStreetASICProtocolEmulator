"""A teammate's run from start to a checked result, with a stand-in for Kaggle."""
import json
import subprocess
import sys
import zipfile

import pytest

from asicgen import improver
from asicgen.contract import ROOT
from asicgen.gen import measure
from asicgen.tio.corpus import PROGRAMS

sys.path.insert(0, str(ROOT / "tools"))
import check_result  # noqa: E402
import contributor  # noqa: E402
import run_experiment as team  # noqa: E402

TABLE = {"lanes": 2, "fifo": 4, "instructions": [{"name": "out_lsb", "semantics": "(set P0 (and R0 1)) (let R0 (shr R0 1))"}]}


class Fake:
    """Busy at first, then answers every request with the same text."""
    def __init__(self, text):
        self.text, self.busy, self.seeds = text, 1, []

    def submit_gguf(self, jid, repo, rev, files, reqs, template, seed, **kw):
        if self.busy:
            self.busy = 0
            raise RuntimeError("Kernel push error: Maximum batch GPU session count of 2 reached.")
        self.seeds.append(seed)
        self.sent = {r["id"]: [self.text] for r in reqs}
        return "me/kernel"

    def submit(self, jid, model, reqs, context, seed, kernel):
        return self.submit_gguf(jid, 0, 0, 0, reqs, 0, seed)

    def wait(self, ref, jid, **kw):
        return dict(log={}, texts=self.sent)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(measure, "measure", lambda d, workers: dict(
        ok=True, lane_um2=40000 + len(str(d)), logic_ps=5000, passed=15, of=15, failed={}, total_words=150, words=dict.fromkeys(PROGRAMS, 10), log=""))
    monkeypatch.setattr(improver, "chip", lambda modules: dict(ok=True, area=len(str(modules)), delay=100, log=""))
    monkeypatch.setattr(improver, "anatomy", lambda name, modules: "")
    monkeypatch.setattr(improver, "programs_pass", lambda design, modules: {})


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Whole runs, with quick numbers in place of synthesis and simulation."""
    monkeypatch.setenv("KAGGLE_OWNER", "me")

    def go(kind, text, name="ann", **short):
        f = Fake(text)
        a = team.agent(kind, f"team-{kind}-{name}", f, tmp_path)
        team.begin(kind, a, name)
        a.s.update(short)
        team.drive(kind, a, pause=0)
        return f, team.pack(kind, f"team-{kind}-{name}", tmp_path, tmp_path)
    return go


def edit(path, change):
    """The same zip after somebody changed the numbers and fixed the hash."""
    about, s = check_result.load(path)
    change(s)
    text = json.dumps(s)
    about["state_sha256"] = check_result.hashlib.sha256(text.encode()).hexdigest()
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("about.json", json.dumps(about))
        z.writestr(team.EXPERIMENTS[about["experiment"]][0], text)


def test_design_run_is_recomputed(run, monkeypatch, capsys):
    f, z = run("design", f"```json\n{json.dumps(TABLE)}\n```", rounds=1, samples=1)
    assert f.seeds[0] >= 1000 and "me/kernel" not in zipfile.ZipFile(z).read("designer.json").decode()
    monkeypatch.setattr(sys, "argv", ["x", str(z)])
    assert not check_result.main() and "1 of 1 tables valid" in capsys.readouterr().out
    edit(z, lambda s: s["pool"][0].update(cost=5))
    assert check_result.main() and "WRONG: t0" in capsys.readouterr().out


def test_architect_goes_on_from_the_shared_run(run):
    before = (ROOT / "runs" / "arch-q4" / "architect.json").read_text()
    f, z = run("architect", "nothing useful")
    s = check_result.load(z)[1]
    assert s["stage"] == "FAILED" and s["chosen"] and not check_result.architect(s)
    s["pool"]["ISA"][0]["cost"] -= 1
    assert check_result.architect(s)
    assert (ROOT / "runs" / "arch-q4" / "architect.json").read_text() == before


def test_improver_run_is_replayed(run):
    old = (ROOT / "designs" / "four_lane" / "fifo.sv").read_text()
    s = check_result.load(run("improve", "nothing useful", rounds=1)[1])[1]
    assert not s["tried"][0].get("chip") and not check_result.improve(s)
    good = old.replace("assign ok = count != 0;", "assign ok = |count;")
    s["tried"].append(dict(module="fifo", used=True, rtl=good))
    assert good != old and "not the result" in check_result.improve(s)[0]
    s["modules"]["fifo"] = good
    s["now"] = improver.chip(s["modules"])
    assert not check_result.improve(s)                                   # the proof itself is real here
    s["tried"][-1]["rtl"] = s["modules"]["fifo"] = old.replace("rd <= rd + 1'b1", "rd <= rd")
    assert any("rewrite of fifo" in b for b in check_result.improve(s))
    s["tried"].append(dict(module="fifo", used=True, rtl=old.replace("endmodule", "  initial $finish;\nendmodule")))
    assert "not allowed" in check_result.improve(s)[-1]


def test_other_errors_stop_and_names_differ(tmp_path):
    class Broken(Fake):
        def submit_gguf(self, *a, **kw):
            raise RuntimeError("404 no such model")
    a = team.agent("design", "team-design-bob", Broken(""), tmp_path)
    team.begin("design", a, "bob")
    with pytest.raises(RuntimeError, match="404"):
        team.drive("design", a, pause=0)
    b = team.agent("design", "team-design-eve", Fake(""), tmp_path)
    team.begin("design", b, "eve")
    assert a.s["seed"] != b.s["seed"]


def test_hidden_programs_run_again(run, monkeypatch):
    from asicgen.bench import chipbench
    monkeypatch.setattr(chipbench, "build", lambda files, out: None)
    s = check_result.load(run("hidden", "no program")[1])[1]
    assert s["model"] == "qwen4-35b" and s["samples"] == 8 and s["round"] == 3 and not check_result.hidden(s)
    source = (ROOT / "designs/four_lane/programs/uart_tx.s").read_text()
    monkeypatch.setattr(chipbench, "run", lambda d, names, which, programs: {n: dict(passed=False, reason="nothing sent") for n in names})
    s["tasks"]["i2s_tx" if "i2s_tx" in s["tasks"] else next(iter(s["tasks"]))].append(dict(passed=True, source=source))
    assert "nothing sent" in check_result.hidden(s)[0]


def test_track_a_goes_from_the_architect_to_the_coder(tmp_path, monkeypatch):
    import track_a
    from asicgen.architect import Architect
    contract = json.loads((ROOT / "contracts" / "sync_fifo" / "contract.json").read_text())
    plan = [{k: v for k, v in contract.items() if k != "clock_ns"}, {**contract, "name": "other"}]
    monkeypatch.setattr(Architect, "step", lambda self: "DONE")
    monkeypatch.setattr(Architect, "spec", lambda self: dict(modules=plan))

    def verified(self):
        self.s["modules"]["sync_fifo"]["state"], self.s["modules"]["other"]["state"] = "READY", "FAILED"
        self.save()
        return "finished"
    monkeypatch.setattr(track_a.Verifier, "step", verified)

    def coded(self):
        if self.s["round"]:
            self.s["modules"]["sync_fifo"]["state"] = "PASS"
            self.save()
            return "finished"
        self.s["round"] = 1
        self.save()
        return "submitted x"
    monkeypatch.setattr(track_a.Run, "step", coded)
    a = team.agent("tracka", "team-tracka-ann", Fake(""), tmp_path)
    team.begin("tracka", a, "ann")
    said = []
    assert "1 of 2 planned modules" in team.drive("tracka", a, pause=0, tell=lambda x: said.append(team.summary("tracka", a)))
    assert said[0] == "coder round 1, 1 GENERATE" and a.part("code").s["model"] == a.part("verify").s["model"] == "qwen4-35b"
    assert a.part("code").s["seed"] == a.s["seed"] and list(a.part("code").s["modules"]) == ["sync_fifo"]
    assert len(team.folders("tracka", "team-tracka-ann", tmp_path)) == 4


def test_a_lost_job_is_sent_again_a_few_times(tmp_path):
    class Lossy(Fake):
        def wait(self, ref, jid, **kw):
            raise RuntimeError("error\njob wrote no replies\n")
    f = Lossy("")
    a = team.agent("design", "team-design-bob", f, tmp_path)
    team.begin("design", a, "bob")
    with pytest.raises(RuntimeError, match="no replies"):
        team.drive("design", a, pause=0)
    assert len(f.seeds) == team.LOST + 1 and len(set(f.seeds)) == 1


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A clone whose settings and environment name somebody else, as the real one does."""
    def git(*args, at=tmp_path / "work"):
        return subprocess.run(["git", *args], cwd=at, capture_output=True, text=True, check=True).stdout.strip()
    for k in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{k}_NAME", contributor.OWNER)
        monkeypatch.setenv(f"GIT_{k}_EMAIL", "owner@example.com")
    git("init", "-q", "--bare", "-b", "main", str(tmp_path / "hub"), at=tmp_path)
    git("clone", "-q", str(tmp_path / "hub"), str(tmp_path / "work"), at=tmp_path)
    (tmp_path / "work" / "a").write_text("a")
    (tmp_path / "work" / ".gitignore").write_text(".claude/settings.local.json\n")
    git("add", ".")
    git("commit", "-qm", "first")
    git("push", "-q", "origin", "HEAD:main")
    return git


def test_commits_carry_the_teammates_name(repo, tmp_path, monkeypatch):
    root, home = tmp_path / "work", tmp_path / "home"
    with pytest.raises(SystemExit):
        contributor.who(root)
    monkeypatch.setattr(contributor, "lookup", lambda login: ("ann-dev", 42))
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text('{"model": "x", "env": {"A": "1"}}')
    contributor.setup(everywhere=True, root=root, home=home)
    kept = json.loads((home / ".claude" / "settings.json").read_text())
    assert kept["model"] == "x" and kept["env"]["A"] == "1" and kept["attribution"] == dict(commit="", pr="")
    contributor.switch("results-ann", root)
    a = team.agent("design", "team-design-ann", Fake(f"```json\n{json.dumps(TABLE)}\n```"), root / "runs")
    team.begin("design", a, "ann")
    a.s.update(rounds=2, samples=1)
    (root / "a").write_text("not part of the run")
    team.drive("design", a, pause=0, tell=lambda said: team.report("design", a, "team-design-ann", "results-ann", said, root))
    log = repo("log", "--format=%an|%ae|%cn|%ce|%s|%b", "results-ann", at=tmp_path / "hub").splitlines()
    assert len(log) == 4 and all(x.startswith("|".join(["ann-dev", "42+ann-dev@users.noreply.github.com"] * 2) + "|Second run") for x in log[:3])
    assert log[3].startswith(contributor.OWNER) and repo("show", "results-ann:a", at=tmp_path / "hub") == "a"
    assert "settings.local" not in repo("ls-tree", "-r", "--name-only", "results-ann", at=tmp_path / "hub")
    repo("clone", "-q", str(tmp_path / "hub"), str(tmp_path / "new"), at=tmp_path)                # a new machine goes on from GitHub
    contributor.switch("results-ann", tmp_path / "new")
    assert team.agent("design", "team-design-ann", Fake(""), tmp_path / "new" / "runs").step() == "finished"


def test_a_failed_push_is_taken_along_later(repo, tmp_path, monkeypatch):
    root = tmp_path / "work"
    monkeypatch.setattr(contributor, "lookup", lambda login: ("ann-dev", 42))
    contributor.setup(root=root)
    contributor.switch("results-ann", root)
    (tmp_path / "hub").rename(tmp_path / "gone")
    (root / "b").write_text("1")
    assert contributor.publish(["b"], "one", "results-ann", root, pause=0).startswith("NOT PUSHED YET")
    (tmp_path / "gone").rename(tmp_path / "hub")
    assert contributor.publish(["b"], "one", "results-ann", root, pause=0).startswith("saved")
    assert repo("show", "results-ann:b", at=tmp_path / "hub") == "1"


@pytest.mark.parametrize("login,kind", [("claude", "User"), ("RatChakraborty", "User"), ("some-app[bot]", "Bot")])
def test_only_a_persons_own_account_is_taken(login, kind, monkeypatch):
    monkeypatch.setattr(contributor, "_has", lambda p: True)
    monkeypatch.setattr(contributor.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, json.dumps(dict(login=login, id=1, type=kind))))
    with pytest.raises(SystemExit):
        contributor.lookup()
