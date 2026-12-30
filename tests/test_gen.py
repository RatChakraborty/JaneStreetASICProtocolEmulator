import json
import subprocess
from pathlib import Path

import pytest

from asicgen import isa
from asicgen.bench import chipbench
from asicgen.gen import compiler, fuzz, measure, table
from asicgen.tio.corpus import PROGRAMS
from asicgen.tio.lang import parse

TABLES = sorted((Path(__file__).parent.parent / "runs/gen-1/tables").glob("*.json"))
RICH = dict(pin_slots=16, fifo=8, lanes=2, instructions=[
    dict(name="out_msb", semantics="(set P0 (shr R0 E0)) (let R0 (shl R0 1)) (adv K0)"),
    dict(name="man", semantics="(repeat E0 (set P0 (xor (and R0 1) 1)) (adv E1) (set P0 (and R0 1)) (let R0 (shr R0 1)) (adv E1))"),
    dict(name="mix", semantics="(let R0 (and|or R0 E0)) (let R1 (add|sub R1 E1)) (push R1)")])


def test_random_programs_match_the_language_simulator(tmp_path):
    t, where = table.Table(RICH), "asicgen.gen.fuzz"
    jobs, bad = measure.programs(t, {n: [p] for n, p in fuzz.PROGS.items()}, where)
    assert not bad
    measure.write(t, tmp_path)
    res = chipbench.run(tmp_path, list(jobs), which=where, programs=jobs)
    assert {n: r["reason"] for n, r in res.items() if not r["passed"]} == {}


def test_a_table_with_only_base_instructions_runs_protocols(tmp_path):
    t = table.Table({})
    names = ["uart_rx", "spi_slave", "i2c_read", "usb_ls_tx", "can_tx"]
    jobs, bad = measure.programs(t, {n: [measure.settle(PROGRAMS[n]["prog"])] for n in names}, "visible")
    measure.write(t, tmp_path)
    res = chipbench.run(tmp_path, names, which="visible", programs=jobs)
    assert not bad and {n: r["reason"] for n, r in res.items() if not r["passed"]} == {}


@pytest.mark.parametrize("d, why", [
    (dict(lanes=5), "lanes"), (dict(small=[1, 2]), "small"), (dict(speed=3), "unknown"),
    (dict(instructions=[dict(name="add2", semantics="(let R0 (mul R0 2))")]), "bad expression"),
    (dict(instructions=[dict(name="w", semantics="(if R0 (seq (adv K0)) (seq))")]), "can hold only"),
    (dict(instructions=[dict(name=f"i{k}", semantics=f"(let R0 (add R0 {k}))") for k in range(20)]), "too many")])
def test_bad_tables_are_refused_with_a_reason(d, why):
    with pytest.raises((isa.SpecError, ValueError), match=why):
        table.Table(d)


def test_two_operands_in_one_register_do_not_hide_a_write():
    d = dict(instructions=[dict(name="pair", semantics="(let R0 (add R0 1)) (let R1 (xor R1 R2))")])
    t = table.Table(d)
    code = t.instrs["pair"].code

    def uses(text):
        lane = compiler.Lane(t, parse(text), {})
        return any(isinstance(w, int) and w >> 11 == code for w in lane.code)
    assert uses("(let a (add a 1)) (let b (xor b c))")
    assert not uses("(let a (add a 1)) (let b (xor b a))")


@pytest.mark.parametrize("path", TABLES, ids=lambda p: p.stem)
def test_saved_tables_are_valid(path):
    table.Table(json.loads(path.read_text()))


def test_committed_design_matches_its_table():
    from asicgen.contract import ROOT
    from asicgen.gen import rtl, table
    d = ROOT / "designs" / "generated_c1"
    for name, text in rtl.generate(table.Table(json.loads((d / "table.json").read_text()))).items():
        assert (d / name).read_text() == text, f"{name} is out of date, run asicgen.gen.design"


def test_deep_queues_keep_every_value_in_order(tmp_path):
    root = Path(__file__).resolve().parent.parent
    out = tmp_path / "deep.vvp"
    subprocess.run(["iverilog", "-g2012", "-o", out, root / "tests/rtl/deep_tb.v", root / "asicgen/gen/blocks/deep.sv",
                    root / "asicgen/gen/blocks/fifo.sv", root / "asicgen/bench/sram.v"], check=True)
    r = subprocess.run(["vvp", "-n", out], capture_output=True, text=True, timeout=300)
    assert r.stdout.startswith("PASS"), r.stdout
