import json
import re

from asicgen.contract import ROOT
from layout import assemble as a


def rects(lef, layer="Metal4"):
    obs = lef[lef.index("  OBS"):]
    part = re.search(rf"LAYER {layer}[^;]*;(.*?)(?=LAYER|END)", obs, re.S)[1]
    return [tuple(map(float, r)) for r in re.findall(r"RECT ([\d.]+) ([\d.]+) ([\d.]+) ([\d.]+)", part)]


def test_only_the_supply_columns_are_opened():
    lef = (a.HERE / "vendor" / f"{a.MACRO}.lef").read_text()
    supply = {tuple(map(float, m)) for m in re.findall(r"RECT ([\d.]+) 45\.465 ([\d.]+) 118\.78", lef)}
    assert len(supply) == 16
    blocked = lambda rs, x: any(x0 <= x <= x1 and y0 <= 42 <= y1 for x0, y0, x1, y1 in rs)
    before, after = rects(lef), rects(a.open_supply_gap(lef))
    changed = [x / 100 for x in range(23680) if blocked(before, x / 100) != blocked(after, x / 100)]
    assert changed and all(any(x0 - 0.27 <= x <= x1 + 0.27 for x0, x1 in supply) for x in changed)
    assert all(not blocked(after, (x0 + x1) / 2) for x0, x1 in supply)


def test_changes_replace_settings_and_unknown_ones_are_refused(tmp_path):
    d = ROOT / "designs" / "four_lane"
    a.assemble(d, tmp_path, {"density": 42, "clock_ns": 16.0, "config": {"SYNTH_STRATEGY": "DELAY 1"}})
    c = json.loads((tmp_path / "src" / "config.json").read_text())
    assert c["PL_TARGET_DENSITY_PCT"] == 42 and c["SYNTH_STRATEGY"] == "DELAY 1" and c["CLOCK_PERIOD"] == 16.0
    assert (tmp_path / "src" / f"{a.MACRO}.lef").exists()
    try:
        a.assemble(d, tmp_path, {"densty": 1})
    except ValueError as e:
        assert "densty" in str(e)
    else:
        raise AssertionError("a misspelled setting was accepted")
