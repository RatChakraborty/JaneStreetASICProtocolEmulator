"""Module contracts: what a coder must build and what a verifier must test.

A contract directory holds contract.json (ports, behavior, budgets) and model.py
(a Python reference model plus test scenarios).
"""
import importlib.util
import json
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Port:
    name: str
    dir: str
    width: int = 1


@dataclass(frozen=True)
class Contract:
    name: str
    ports: tuple
    behavior: str
    area_budget_um2: float
    clock_ns: float

    @property
    def inputs(self):
        """Inputs driven by scenarios. The harness drives clk itself."""
        return [p for p in self.ports if p.dir == "input" and p.name != "clk"]

    @property
    def outputs(self):
        return [p for p in self.ports if p.dir == "output"]

    def header(self):
        rows = []
        for p in self.ports:
            rng = f"[{p.width - 1}:0] " if p.width > 1 else ""
            rows.append(f"    {p.dir} logic {rng}{p.name}")
        return f"module {self.name} (\n" + ",\n".join(rows) + "\n);"


def parse(d):
    ports = tuple(Port(**p) for p in d["ports"])
    names = [p.name for p in ports]
    for n in [d["name"], *names]:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", n):
            raise ValueError(f"bad identifier {n!r}")
    if len(set(names)) != len(names):
        raise ValueError("duplicate port")
    if any(p.dir not in ("input", "output") or type(p.width) is not int or p.width < 1 for p in ports):
        raise ValueError("bad port direction or width")
    if not {"clk", "rst_n"} <= set(names):
        raise ValueError("contracts need clk and rst_n")
    return Contract(d["name"], ports, d["behavior"], float(d["area_budget_um2"]),
                    float(d["clock_ns"]))


def load(name, root=ROOT / "contracts"):
    """Return (Contract, Model class, scenarios). Only for model.py files we trust."""
    path = Path(root) / name
    contract = parse(json.loads((path / "contract.json").read_text()))
    spec = importlib.util.spec_from_file_location(f"contract_{name}", path / "model.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return contract, mod.Model, mod.scenarios()
