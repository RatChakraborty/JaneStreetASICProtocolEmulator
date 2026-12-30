"""Write a design directory for the layout flow from a table: python -m asicgen.gen.design TABLE.json DESIGN_DIR [--lanes N]"""
import argparse
import json
from pathlib import Path

from ..contract import ROOT
from ..tio.corpus import PROGRAMS
from . import manual, measure, table

SPOTS = [[3.36, 3.78], [363.04, 3.78], [722.72, 3.78], [1082.40, 3.78]]   # memories side by side along the bottom edge
DEEP = [[363.04 + 359.68 * k, 585.9] for k in range(4)]      # those of deep queues along the top edge, right of the chip's pins


def design(d, out):
    t, out = table.Table(d), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    measure.write(t, out)
    (out / "table.json").write_text(json.dumps(d, indent=1) + "\n")
    n = t.lanes
    # The training programs that pass on the RTL, for the test on the finished netlist.
    ready, _ = measure.programs(t, {k: [measure.settle(p["prog"])] for k, p in PROGRAMS.items()}, "visible")
    failed = measure.measure(d)["failed"]
    (out / "jobs.json").write_text(json.dumps({k: j for k, j in ready.items() if k not in failed}) + "\n")
    pins = json.loads((ROOT / "designs" / "four_lane" / "layout.json").read_text())["pinout"]   # pins are set by the rules
    spec = dict(title=f"Generated protocol emulator with {n} lane{'s' * (n > 1)}", author="RatChakraborty",
                description="Processors with clock-exact pin timing, generated from a table of instructions",
                datasheet="datasheet.md", tiles="8x4", clock_hz=60000000, clock_ns=15.0, density=45,
                # The best settings that the layout optimizer found on the four-lane design (runs/opt-1).
                config={"SYNTH_STRATEGY": "DELAY 4", "PL_TIMING_DRIVEN": True, "DESIGN_REPAIR_MAX_SLEW_PCT": 43,
                        "DESIGN_REPAIR_MAX_CAP_PCT": 43, "RUN_POST_GRT_DESIGN_REPAIR": True, "RUN_POST_GRT_RESIZER_TIMING": True,
                        "PL_RESIZER_SETUP_SLACK_MARGIN": 0.0, "GRT_RESIZER_SETUP_SLACK_MARGIN": 1.95,
                        "PL_RESIZER_HOLD_SLACK_MARGIN": 0.2, "GRT_RESIZER_HOLD_SLACK_MARGIN": 0.15},
                memories={f"mem{k}.ram": SPOTS[k] for k in range(n)} | ({f"deep{k}.mem.ram": [*DEEP[k], "N"] for k in range(n)} if t.d["fifo"] == 128 else {}), pinout=pins)
    (out / "layout.json").write_text(json.dumps(spec, indent=1) + "\n")
    rows = "\n".join(f"| {i['name']} | `{i['semantics']}` |" for i in d["instructions"]) or "| none | |"
    (out / "datasheet.md").write_text(f"""## How it works

Each of the {n} lanes runs its own program of 16-bit words from a 256-word memory. An instruction takes one clock per word, and
drives pins at exact clock distances. A host loads programs and exchanges values over SPI. The Verilog is generated from
`table.json` by `asicgen/gen`, whose compiler also writes the programs. Besides the base instructions the lanes have:

| Name | Meaning |
|---|---|
{rows}

## How to test

`ISA.md` in the design's directory explains how to write a program. Its first example sends serial data at 115200 baud on `uo[1]`. `python asm.py uart.txt >
uart.json` translates it, and `tools/protohost.py` loads it over SPI (`ui[0]` clock, `ui[1]` chip select, `ui[2]` data in, `uo[0]` data out) from the
demo board and exchanges values with it. The clock is 60 MHz, and SPI may run at up to 3.75 MHz.

## External hardware

An SPI host, such as the RP2350 on the demo board, and whatever the loaded protocol talks to. Open-drain protocols need pull-up resistors.
""")
    manual.write(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("table")
    ap.add_argument("out")
    ap.add_argument("--lanes", type=int)
    a = ap.parse_args()
    d = json.loads(Path(a.table).read_text())
    design(dict(d, **({"lanes": a.lanes} if a.lanes else {})), a.out)
