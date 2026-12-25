"""Chip specification: blocks, wiring and the limits every design must meet.

The checker works on data and generates the top level itself, so no model writes the
pin interface. A spec that passes has consistent widths, exactly one driver per bit, a
reader for every output and an area plan that fits the tiles.
"""
import re
from dataclasses import dataclass

from . import contract, synth

TILE_UM2 = 202.0 * 155.0 * 32             # 8x4 tiles, nominal
FILL = 0.6                                # planned share for cells and macros, rest is routing and clock
SRAM_UM2 = 236.8 * 118.78
SRAM_BLOCK = "sram_256x16"
TOP = "tt_um_protocol_emulator"
PINS_IN = {"clk": 1, "rst_n": 1, "ena": 1, "ui_in": 8, "uio_in": 8}
PINS_OUT = {"uo_out": 8, "uio_out": 8, "uio_oe": 8}
SRAM = {"name": SRAM_BLOCK, "behavior": "", "area_budget_um2": SRAM_UM2, "clock_ns": 16, "ports": [
    {"name": "clk", "dir": "input"}, {"name": "rst_n", "dir": "input"},
    {"name": "en", "dir": "input"}, {"name": "we", "dir": "input"},
    {"name": "addr", "dir": "input", "width": 8}, {"name": "wdata", "dir": "input", "width": 16},
    {"name": "rdata", "dir": "output", "width": 16}]}
NAME = r"[a-z][a-z0-9_]*"


@dataclass
class ChipSpec:
    contracts: dict
    instances: list
    top: str
    area_um2: float


def _ref(text, nets, where):
    """Parse net, net[h:l], net[i] or a sized constant. Returns (net or None, lo, width)."""
    m = re.fullmatch(r"(\d+)'(?:d(\d+)|b([01]+)|h([0-9a-fA-F]+))", text)
    if m:
        w = int(m[1])
        val = int(m[2]) if m[2] else int(m[3], 2) if m[3] else int(m[4], 16)
        if not 1 <= w <= 64 or val >= 1 << w:
            raise ValueError(f"{where}: bad constant {text}")
        return None, 0, w
    m = re.fullmatch(rf"({NAME})(?:\[(\d+)(?::(\d+))?\])?", text)
    if m and m[1] not in nets:
        raise ValueError(f"{where}: nothing drives {m[1]!r}, which is not a declared net. Add an output with this "
                         "name to the module that computes the value, or connect an existing net")
    if not m:
        raise ValueError(f"{where}: {text!r} is not a net, a slice of one or a sized constant")
    if m[2] is None:
        return m[1], 0, nets[m[1]]
    hi, lo = int(m[2]), int(m[3] or m[2])
    if hi < lo or hi >= nets[m[1]]:
        raise ValueError(f"{where}: {text} is outside {m[1]}, which is {nets[m[1]]} bits")
    return m[1], lo, hi - lo + 1


def check(d, min_behavior=80):
    """Return (ChipSpec or None, list of problems). Reports many problems at once.

    Wiring is by name where nothing else is said: a port connects to the net of the same name,
    an output creates its net, and a module that no instance mentions gets one instance."""
    bad, broken = [], set()
    if not isinstance(d, dict) or not isinstance(d.get("modules"), list) \
            or not isinstance(d.get("nets", {}), dict) or not isinstance(d.get("instances", []), list):
        return None, ["the spec needs a modules list, and nets and instances may only be an object and a list"]
    contracts = {SRAM_BLOCK: contract.parse(SRAM)}
    for m in d["modules"]:
        label = m.get("name", "?") if isinstance(m, dict) else "?"
        try:
            c = contract.parse({"clock_ns": 16, **m})
            if c.name in contracts or c.name == TOP:
                raise ValueError("name already used")
            if len(c.behavior) < min_behavior:
                raise ValueError("behavior is too short to build or test from")
            if c.area_budget_um2 <= 0:
                raise ValueError("area_budget_um2 must be positive")
            if not c.outputs:
                raise ValueError("no outputs")
            contracts[c.name] = c
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            broken.add(str(label))
            bad.append(f"module {label}: {type(e).__name__ if isinstance(e, KeyError) else ''} {e}".replace(":  ", ": "))
    nets = {**PINS_IN, **PINS_OUT}
    for n, w in d.get("nets", {}).items():
        if nets.get(n) == w and type(w) is int:
            continue                       # repeats a pin of the chip, which changes nothing
        if n in nets or not re.fullmatch(NAME, n) or not isinstance(w, int) or not 1 <= w <= 256:
            bad.append(f"net {n}: needs a new lower-case name and a width from 1 to 256")
        else:
            nets[n] = w
    listed = list(d.get("instances", []))
    used = {i.get("module") for i in listed if isinstance(i, dict) and isinstance(i.get("module"), str)}
    listed += [{"name": f"{m}_i", "module": m} for m in contracts if m != SRAM_BLOCK and m not in used]
    for i in listed:
        c = contracts.get(i.get("module")) if isinstance(i, dict) and isinstance(i.get("module"), str) else None
        conn = i.get("connect", {}) if c else {}
        for p in c.outputs if c and isinstance(conn, dict) else ():
            n = conn.get(p.name, p.name)
            if isinstance(n, str) and re.fullmatch(NAME, n):
                nets.setdefault(n, p.width)
    drivers = {n: [1 if n in PINS_IN else 0] * w for n, w in nets.items()}
    who = {n: set() for n in nets}
    readers, seen, insts = set(PINS_OUT), set(), []
    for i in listed:
        name, mod = (i.get("name"), i.get("module")) if isinstance(i, dict) else (None, None)
        if not isinstance(name, str) or not re.fullmatch(NAME, name) or name in seen or name in nets:
            bad.append(f"instance {name!r}: needs a new lower-case name")
            continue
        seen.add(name)
        if not isinstance(mod, str) or mod not in contracts:
            if str(mod) in broken:
                continue                   # its own problem is already reported
            bad.append(f"instance {name}: module {mod!r} is not defined")
            continue
        conn = i.get("connect", {})
        if not isinstance(conn, dict):
            bad.append(f"instance {name}: connect must be an object")
            continue
        conn = {"clk": "clk", "rst_n": "rst_n", **conn}
        ports = {p.name: p for p in contracts[mod].ports}
        for x in sorted(set(conn) - set(ports)):
            bad.append(f"instance {name}: module {mod} has no port {x}")
        for p in ports.values():
            where = f"instance {name}, port {p.name}"
            if p.name not in conn and p.dir == "input" and p.name not in nets:
                bad.append(f"{where}: input is not connected, and no output or net is named {p.name}. Add an output "
                           "with this name to the module that computes it")
                continue
            conn.setdefault(p.name, p.name)
            try:
                net, lo, w = _ref(str(conn[p.name]), nets, where)
            except ValueError as e:
                bad.append(str(e))
                continue
            if w != p.width:
                bad.append(f"{where}: port is {p.width} bits but {conn[p.name]} is {w}")
            elif p.dir == "input":
                readers.add(net)
            elif net is None:
                bad.append(f"{where}: an output cannot drive a constant")
            else:
                who[net].add(name)
                for b in range(lo, lo + w):
                    drivers[net][b] += 1
        insts.append((name, mod, conn))
    for n, ds in drivers.items():
        none, many = [b for b, k in enumerate(ds) if k == 0], [b for b, k in enumerate(ds) if k > 1]
        if none and n in readers and not broken:   # a rejected module may be the missing driver
            bad.append(f"net {n}: bits {none} are used but nothing drives them")
        if many:
            bad.append(f"net {n}: bits {many} have more than one driver: {', '.join(sorted(who[n]))}")
    if not broken:                         # a rejected module may be the missing reader
        for n in nets:
            if n not in readers and who[n]:
                bad.append(f"net {n}: {', '.join(sorted(who[n]))} drives it but no module reads it. Give the module that "
                           "needs this value an input with this name, or remove the output")
        for n in ("ui_in", "uio_in"):
            if n not in readers:
                bad.append(f"chip pin {n}: no module reads it, so programs cannot see these pins. Give the module that "
                           f"samples pins an 8-bit input named {n}")
    area = sum(contracts[m].area_budget_um2 for _, m, _ in insts)
    if area > FILL * TILE_UM2:
        bad.append(f"planned area {area:.0f} um^2 exceeds the {FILL * TILE_UM2:.0f} um^2 allowed")
    if bad:
        return None, bad
    top = _top(contracts, nets, insts)
    r = synth.elaborate(top + "".join(_stub(c) for c in contracts.values()), TOP)
    if not r.ok:
        return None, ["generated top level does not elaborate: " + r.log[-800:]]
    return ChipSpec(contracts, insts, top, area), []


def _stub(c):
    return "(* blackbox *) " + c.header() + "\nendmodule\n"


def _top(contracts, nets, insts):
    pins = [f"    input wire {f'[{w - 1}:0] ' if w > 1 else ''}{n}" for n, w in PINS_IN.items()]
    pins += [f"    output wire [{w - 1}:0] {n}" for n, w in PINS_OUT.items()]
    out = ["`default_nettype none", f"module {TOP} (\n" + ",\n".join(pins) + "\n);"]
    out += [f"  wire [{w - 1}:0] {n};" for n, w in nets.items() if n not in PINS_IN and n not in PINS_OUT]
    for name, mod, conn in insts:
        rows = ",\n".join(f"      .{p.name}({conn.get(p.name, '')})" for p in contracts[mod].ports)
        out.append(f"  {mod} {name} (\n{rows}\n  );")
    return "\n".join(out) + "\nendmodule\n`default_nettype wire\n"


def contradictions(d):
    """{module: problems} for full descriptions that cannot be built with the plan's ports. Simple text checks, so an
    empty answer does not prove that the modules fit together."""
    ports = {m["name"]: {p["name"]: p.get("width", 1) for p in m["ports"]} for m in d["modules"]}
    out = {}
    for m in d["modules"]:
        if "behavior" not in m:
            continue
        text, own, bad = m["behavior"], ports[m["name"]], []
        for other, ps in ports.items():
            for n in ps:
                # Only names that cannot be plain English words, or that the text marks as signals.
                if n not in own and re.search(rf"`{n}`|\b{n}\b" if "_" in n else rf"`{n}`", text):
                    bad.append(f"it uses {n}, which is not one of its ports")
        for n, w in own.items():
            for a, b in re.findall(rf"\b{n}\[(\d+)(?::(\d+))?\]", text):
                if max(int(a), int(b or 0)) >= w and int(a) != w:      # name[8] often states the width
                    bad.append(f"it uses {n}[{a}{':' + b if b else ''}], but {n} has {w} bits")
        for a, b in re.findall(r"\bbits? (\d+)(?:\s*(?:-|to)\s*(\d+))?", text):
            if int(b or a) > max(own.values()):
                bad.append(f"it uses bit {b or a}, but its widest port has {max(own.values())} bits")
        if bad:
            out[m["name"]] = list(dict.fromkeys(bad))
    return out
