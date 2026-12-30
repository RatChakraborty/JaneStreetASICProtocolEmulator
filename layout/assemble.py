"""Write a Tiny Tapeout project for one design: python -m layout.assemble DESIGN_DIR OUT_DIR [CHANGES]

CHANGES is a JSON object that replaces entries of layout.json, for example '{"density": 40}'.
Its "config" entry is added to the design's own."""
import json
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MACRO = "RM_IHPSG13_1P_256x16_c2_bm_bist"
PINS = [f"{k}[{i}]" for k in ("ui", "uo", "uio") for i in range(8)]


# Wire values for the estimates before routing, in kOhm and pF per um. The process setup leaves them empty, so the
# flow uses the technology file, whose 0.09 fF per um leaves out coupling. A routed design has 0.177 (tools/wire_rc.py),
# and with the lower value the optimizer stopped 5.5 ns too early. Resistance is 0.103 Ohm per square at 0.2 um.
WIRES = {"*": {f"Metal{i}": {"res": 5.15e-4, "cap": 1.8e-4} for i in (2, 3, 4)}}


def open_supply_gap(lef):
    """The macro's abstract without the blocked strip between its two supply columns.

    Each column is split at y 39 to 45 um, and the abstract blocks Metal4 there. The power stripes cross the
    strip, so the power check reports 9 shorts per memory, in the unchanged example too. The real layout has no
    metal there except the ground columns (tools/probe_memory.py), and other blockages cover the rest."""
    out, n = re.subn(r"\n *RECT [\d.]+ 39\.085 [\d.]+ 45\.205 ;", "", lef)
    if n != 16:
        raise ValueError(f"expected 16 blocked strips in the memory's abstract, found {n}")
    return out


def config(spec):
    """The example's configuration with this design's clock, density and memories."""
    c = json.loads((HERE / "vendor" / "config.json").read_text())
    c.pop("//", None)
    c["CLOCK_PERIOD"] = spec["clock_ns"]
    c["PL_TARGET_DENSITY_PCT"] = spec["density"]
    c["MACROS"][MACRO]["instances"] = {
        k: dict(location=xy[:2], orientation=(xy[2:] or ["FS"])[0]) for k, xy in spec["memories"].items()}   # FS: pins face up
    c["MACROS"][MACRO]["lef"] = [f"dir::{MACRO}.lef"]
    c["PDN_MACRO_CONNECTIONS"] = [f"{k} VPWR VGND {rail} VSS!" for k in spec["memories"] for rail in ("VDD!", "VDDARRAY!")]
    c["LAYERS_RC"] = WIRES
    c["SIGNAL_WIRE_RC_LAYERS"] = c["CLOCK_WIRE_RC_LAYERS"] = ["Metal2", "Metal3", "Metal4"]
    c.update(spec.get("config", {}))
    return c


def assemble(design, out, changes=None):
    design, out = Path(design), Path(out)
    spec = json.loads((design / "layout.json").read_text())
    changes = dict(changes or {})
    unknown = set(changes) - {"config", "clock_ns", "density", "memories"}
    if unknown:
        raise ValueError(f"cannot change {sorted(unknown)}")
    extra = {**spec.get("config", {}), **changes.pop("config", {})}
    spec = {**spec, **changes, "config": extra}
    (out / "src").mkdir(parents=True, exist_ok=True)
    (out / "docs").mkdir(exist_ok=True)
    rtl = sorted(p.name for p in design.iterdir() if p.suffix in (".v", ".sv"))
    for n in rtl:
        shutil.copy(design / n, out / "src" / n)
    shutil.copy(HERE / "sram_macro.v", out / "src")
    for n in ("pdn_cfg.tcl", "sram_bb.v"):
        shutil.copy(HERE / "vendor" / n, out / "src")
    for n in ("librelane_plugin_sram_pdn.py", "odb_stripes.py", "LICENSE"):
        shutil.copy(HERE / "vendor" / n, out)
    (out / "src" / f"{MACRO}.lef").write_text(open_supply_gap((HERE / "vendor" / f"{MACRO}.lef").read_text()))
    (out / "src" / "config.json").write_text(json.dumps(config(spec), indent=2))
    q = json.dumps
    info = ["project:", f"  title: {q(spec['title'])}", f"  author: {q(spec['author'])}", '  discord: ""',
            f"  description: {q(spec['description'])}", '  language: "SystemVerilog"',
            f"  clock_hz: {spec['clock_hz']}", f"  tiles: {q(spec['tiles'])}", '  top_module: "tt_um_protocol_emulator"',
            "  source_files:", *(f"    - {q(n)}" for n in [*rtl, "sram_macro.v", "sram_bb.v"]), "pinout:",
            *(f"  {p}: {q(spec['pinout'].get(p, ''))}" for p in PINS), "yaml_version: 6", ""]
    (out / "info.yaml").write_text("\n".join(info))
    shutil.copy(design / spec["datasheet"], out / "docs" / "info.md")
    return spec


if __name__ == "__main__":
    assemble(*sys.argv[1:3], json.loads(sys.argv[3]) if len(sys.argv) > 3 else None)
