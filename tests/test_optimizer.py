import json

import numpy as np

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
