"""A teammate's run from start to a checked result, with a stand-in for Kaggle."""
import json
import sys
import zipfile

import pytest

from asicgen import improver
from asicgen.contract import ROOT
from asicgen.gen import measure
from asicgen.tio.corpus import PROGRAMS

sys.path.insert(0, str(ROOT / "tools"))
import check_result  # noqa: E402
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
