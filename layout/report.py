"""Print the numbers that matter from a finished or failed flow: python -m layout.report runs/wokwi"""
import json
import sys
from pathlib import Path

KEYS = ("design__instance__area__stdcell", "design__instance__utilization", "design__die__area", "timing__setup__ws",
        "timing__hold__ws", "timing__setup_vio__count", "timing__hold_vio__count", "design__max_slew_violation__count",
        "design__max_cap_violation__count", "route__drc_errors", "route__wirelength", "design__lvs_error__count",
        "antenna__violating__nets", "power__total", "ir__drop__worst", "design__instance__count__stdcell")

if __name__ == "__main__":
    steps = sorted(p for p in Path(sys.argv[1]).glob("[0-9]*") if p.is_dir())
    print("steps run:", len(steps), "last:", steps[-1].name if steps else None)
    states = [p for s in steps for p in s.glob("state_out.json")]
    metrics = json.loads(states[-1].read_text()).get("metrics", {}) if states else {}
    for k in sorted(metrics):
        if any(k == x or k.startswith(x + "__corner") for x in KEYS):
            print("METRIC", k, metrics[k])
    for s in steps:
        t = s / "runtime.txt"
        print("STEP", s.name, t.read_text().strip() if t.exists() else "unfinished")
    for s in steps:                        # the example's guide asks for "all shapes connected" here
        for rpt in s.glob("irdrop.rpt") if "irdrop" in s.name else ():
            print(rpt.read_text()[-3000:])
    for s in steps:                        # the slowest path at each corner after layout
        for rpt in sorted(s.glob("nom_*/max.rpt")) if "stapostpnr" in s.name else ():
            text = rpt.read_text()
            print("PATH", rpt.parent.name, text[text.find("Startpoint"):][:6000])
    if steps and not (steps[-1] / "state_out.json").exists():
        for log in steps[-1].glob("*.log"):
            print("LOG", log.name)
            print(log.read_text()[-4000:])
