"""Hand-written programs on the generated chip with the lowest cost, for protocols that its compiler does not know."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from asicgen.bench import asm, chipbench
from asicgen.gen.compiler import CompileError

CHIP = Path(__file__).resolve().parent.parent / "designs" / "system-1_t43"
TABLE = json.loads((CHIP / "table.json").read_text())
JOBS, BAD = asm.programs(TABLE)


@pytest.mark.parametrize("which", JOBS)
def test_programs(which):
    assert not BAD
    res = chipbench.run(CHIP, list(JOBS[which]), jobs=3, which=which, programs=JOBS[which])
    assert {n: r["reason"] for n, r in res.items() if not r["passed"]} == {}


BROKEN = [("spi_mode1", "(shr d 7)", "(shr d 6)"), ("spi_mode2", "(set SCK 0)\n", "(set SCK 1)\n"), ("spi_mode3", "(set SCK 1)\n", "(set SCK 0)\n"),
          ("i2c_target", "(shr d 1) 66", "(shr d 1) 33"), ("i2c_target", "brz t send", "jmp send"),
          ("i2c_100k", "(adv 300)", "(adv 230)"), ("i2c_100k", "(eq n 2)", "(eq n 3)"),
          ("usb_ls_rx", "(eq ones 6)", "(eq ones 7)"), ("usb_ls_rx", "(adv 40)", "(adv 48)"),
          ("ethernet_tx", "(let d 1544)", "(let d 1536)"), ("ethernet_tx", "rep 120 gap", "rep 90 gap"),
          ("lcd8080", "(set DC b)", "(set DC a)"), ("lcd8080", "(adv 16) (set WR 0) (adv 10)", "(adv 16) (set WR 0) (adv 2)"),
          ("quadrature", "(eq x 1)", "(eq x 3)"), ("quadrature", "(let n (sub n 1))", "(let n 0)"), ("qspi_read", "(repeat 8 (adv 8)", "(repeat 7 (adv 8)"),
          ("qspi_read", "(let q (or (shl q 1) (in IO3))) (let q (or (shl q 1) (in IO2)))", "(let q (or (shl q 1) (in IO2))) (let q (or (shl q 1) (in IO3)))"),
          ("four_at_once", "(let d 36116)", "(let d 36117)"), ("four_at_once", "(add c 12059)", "(add c 12060)")]


def test_checkers_reject_broken_programs():
    def one(b):
        name, old, new = b
        text = asm.source(TABLE, name)
        assert old in text, b
        which = next(w for w in asm.SETS if name in asm.SETS[w])
        job = asm.assemble(TABLE, text.replace(old, new), chipbench.tasks_of(which)[name]["pins"])
        return b if chipbench.run(CHIP, [name], which=which, programs={name: job})[name]["passed"] else None
    with ThreadPoolExecutor(3) as ex:
        assert [b for b in ex.map(one, BROKEN) if b] == []


def test_a_program_that_does_not_fit_is_refused():
    with pytest.raises(CompileError):
        asm.assemble(TABLE, "nop\n" * 256, {"TX": "out"})


@pytest.mark.parametrize("text,message", [
    ("(set TX 1", "has no )"), ("(set TX 1))", "without its ("), ("()", "name of an operation"),
    ("jmp nowhere", "no label nowhere"), ("jmp", "write it as jmp name"), ("nop x", "write it as nop"), ("brz r", "write it as brz r name"),
    ("a:\nnop\na:\njmp a", "label a is there twice"), ("a:\ndjnz n a", "no statement uses a register n"),
    ("rep 0 a\nnop\na:", "from 1 to 255"), ("rep 256 a\nnop\na:", "from 1 to 255"), ("a:\nnop\nrep 3 a", "must come later"), ("rep 3 a\na:", "must come later")])
def test_a_mistake_in_a_program_is_named(text, message):
    with pytest.raises(CompileError) as e:
        asm.assemble(TABLE, text, {"TX": "out"})
    assert message in str(e.value)
