import json
import subprocess

import numpy as np
import pytest

from asicgen import optimizer as opt


def truth(p):
    """A made-up flow with a known optimum: 15.5 ns at density 40, target 15.5 ns and margin 1."""
    return (15.5 + 0.02 * (p["density"] - 40) ** 2 + 0.6 * (p["clock_ns"] - 15.5) ** 2
            + 0.5 * (p["GRT_RESIZER_SETUP_SLACK_MARGIN"] - 1) ** 2 + 2.0 * (not p["after_routing"])
            + 0.4 * (p["SYNTH_STRATEGY"] != "DELAY 3"))


def log(p, **extra):
    m = {"timing__setup__ws": p["clock_ns"] - truth(p), "timing__hold__ws": 0.1, "route__drc_errors": 0,
         "design__lvs_error__count": 0, "antenna__violating__nets": 0, "design__instance__area__stdcell": 340000, **extra}
    return "\n".join(f"2026-12-25T18:00:00.0Z METRIC {k} {v}" for k, v in m.items())


class Fake:
    def __init__(self):
        self.jobs = {}

    def submit(self, tag, design, variants):
        json.dumps(variants)
        self.jobs[tag] = variants

    def wait(self, tag):
        out = {}
        for v in self.jobs[tag]:
            c = v["changes"]["config"]
            out[v["name"]] = log(dict(v["changes"], after_routing=c["RUN_POST_GRT_RESIZER_TIMING"], **c))
        return out


def search(tmp_path, name, rounds):
    o = opt.Optimizer(name, Fake(), tmp_path)
    o.start("d", batch=6, rounds=rounds)
    while o.step() != "finished":
        o = opt.Optimizer(name, o.backend, tmp_path)     # every step restarts from the saved state
    return o


def test_search_beats_random_with_the_same_number_of_builds(tmp_path):
    o = search(tmp_path, "a", 5)
    assert len(o.s["builds"]) == 30
    rng = np.random.default_rng(1)
    luck = np.median([min(truth(opt.sample(rng)) for _ in range(30)) for _ in range(50)])
    assert o.best()["reached_ns"] < luck - 0.1, (o.best()["reached_ns"], luck)


def test_points_stay_inside_the_space_and_differ(tmp_path):
    ps = [b["point"] for b in search(tmp_path, "b", 3).s["builds"]]
    assert len({json.dumps(p) for p in ps}) == len(ps)
    for p in ps:
        for k, s in opt.SPACE.items():
            assert p[k] in s if isinstance(s, list) else s[0] <= p[k] <= s[1]


def test_a_fast_build_with_errors_is_never_the_best(tmp_path):
    o = opt.Optimizer("c", Fake(), tmp_path)
    o.start("d")
    p = dict(opt.DEFAULT, after_routing=True)
    for bad in (dict(route__drc_errors=3), dict(design__lvs_error__count=1), dict(timing__hold__ws=-0.01),
                dict(antenna__violating__nets=1)):
        o.learn(dict(p, clock_ns=15.5), opt.metrics(log(p, timing__setup__ws=3, **bad)), "bad")
    o.learn(p, opt.metrics("no numbers"), "crashed")
    assert o.best() is None
    o.learn(p, opt.metrics(log(p)), "good")
    assert o.best()["name"] == "good"


def test_builds_of_a_similar_design_guide_the_search_but_are_never_its_best(tmp_path):
    a = search(tmp_path, "a", 4)
    o = opt.Optimizer("e", a.backend, tmp_path)
    o.start("d", batch=6, rounds=1, like="a", min_hold=0.12)
    o.learn(a.s["builds"][0]["point"], opt.metrics(log(a.s["builds"][0]["point"])), "first")
    assert o.best()["name"] == "first"
    assert np.isclose(o.s["builds"][0]["cost"] - a.s["builds"][0]["cost"], 5 * 0.02)
    o.step()
    assert a.best()["point"] in o.s["job"]["points"].values()
    o.step()
    assert o.best()["reached_ns"] <= a.best()["reached_ns"] and len(o.s["builds"]) == 7
    points = [json.dumps(p) for p, _ in o.known()]
    assert len(set(points)) == len(points)


def test_changes_only_touch_known_settings():
    from pathlib import Path

    from layout import assemble
    c = opt.changes(opt.DEFAULT)
    root = Path(assemble.__file__).parent.parent
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        spec = assemble.assemble(root / "designs/four_lane", td, c)
        conf = json.loads(Path(td, "src/config.json").read_text())
    assert spec["clock_ns"] == conf["CLOCK_PERIOD"] == 16.6 and conf["PL_RESIZER_HOLD_SLACK_MARGIN"] == 0.2
    assert not any(k.startswith(("ERROR_ON", "RUN_LVS", "TIMING_VIOLATION", "SIGNOFF")) for k in c["config"])


def _gh(monkeypatch, *answers):
    """Actions whose gh gives these answers, either output or (exit code, error). Returns it with the calls and the naps."""
    answers, calls, naps = list(answers), [], []

    def run(args, **_):
        calls.append(args[2:])
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return subprocess.CompletedProcess(args, 0, a, "") if isinstance(a, str) else subprocess.CompletedProcess(args, 1, "", a[1])
    monkeypatch.setattr(opt.subprocess, "run", run)
    monkeypatch.setattr(opt.time, "sleep", naps.append)
    return opt.Actions(), calls, naps


RUNS = json.dumps({"workflow_runs": [{"display_title": "t", "status": "completed", "id": 1}]})
JOBS = json.dumps({"jobs": [{"name": "gds a", "id": 2, "conclusion": "success"}, {"name": "gds b", "id": 3, "conclusion": "cancelled"}]})
COLOURS = (1, "the response contains terminal escape sequences; pass --allow-escape-sequences to output it anyway")


def test_logs_are_read_with_old_and_new_gh_and_without_a_log(monkeypatch):
    a, calls, naps = _gh(monkeypatch, RUNS, JOBS, COLOURS, "METRIC x 1", (1, "gh: Not Found (HTTP 404)"))
    assert a.wait("t") == {"a": "METRIC x 1", "b": ""}
    assert ["--allow-escape-sequences" in c for c in calls] == [False, False, False, True, False] and naps == []


def test_a_short_outage_does_not_end_the_wait(monkeypatch):
    a, _, naps = _gh(monkeypatch, (1, "gh: Bad Gateway (HTTP 502)"), subprocess.TimeoutExpired("gh", 180), (1, "error connecting to api.github.com"), RUNS,
                     json.dumps({"jobs": []}))
    assert a.wait("t") == {} and naps == [opt.PAUSE_S] * 3


def test_a_build_is_never_submitted_twice(monkeypatch):
    a, calls, _ = _gh(monkeypatch, (1, "gh: Bad Gateway (HTTP 502)"))
    with pytest.raises(RuntimeError, match="502"):
        a.gh("dispatches", "-X", "POST", stdin="{}")
    assert len(calls) == 1


def test_a_wrong_request_fails_at_once(monkeypatch):
    a, calls, naps = _gh(monkeypatch, (1, "gh: Bad credentials (HTTP 401)"))
    with pytest.raises(RuntimeError, match="401"):
        a.wait("t")
    assert len(calls) == 1 and naps == []
