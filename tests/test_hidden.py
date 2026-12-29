import pytest

from asicgen.bench import hidden
from asicgen.tio.sim import ProtocolError, World, program
from hidden_solutions import SOLUTIONS, TEXT
from asicgen.tio.lang import parse


def play(name, progs):
    t, w, out, done = hidden.TASKS[name], World(), [], []

    def peer():
        yield from t["check"](w)
        done.append(1)
    agents = {f"p{i}": program(w, f"p{i}", p, t["host_in"] if i == 0 else [], out, []) for i, p in enumerate(progs)}
    w.run({**agents, "peer": peer()}, t["limit"])
    return bool(done) and out == t["expect"]


def test_every_task_has_a_solution():
    assert set(SOLUTIONS) == set(hidden.TASKS)


@pytest.mark.parametrize("name", hidden.TASKS)
def test_the_reference_solution_passes(name):
    assert play(name, SOLUTIONS[name])


@pytest.mark.parametrize("name,old,new", [
    ("ps2_rx", "(xor p 1)", "p"), ("i2s_tx", "(repeat 15", "(repeat 16"), ("i2s_tx", "(let w 1)", "(let w 0)"),
    ("dmx_tx", "(adv 6300)", "(adv 5000)"), ("dmx_tx", "(adv 480)", "(adv 200)"),
    ("mdio_read", "(repeat 32", "(repeat 31"), ("mdio_read", "(repeat 16 (adv 12)", "(repeat 16 (adv 2)"),
    ("lin_header", "(shr i 4) (shr i 5)", "(shr i 4) (shr i 4)"), ("lin_header", "(adv 43750)", "(adv 37000)"),
    ("quadrature", "(eq x 1)", "(eq x 3)"), ("quadrature", "(adv 20)", "(adv 200)"),
    ("dht_read", "(adv 2700)", "(adv 1000)"), ("dht_read", "(adv 62000)", "(adv 30000)"),
    ("qspi_read", "(shl (in IO3) 3) (shl (in IO2) 2)", "(shl (in IO3) 2) (shl (in IO2) 3)"),
    ("qspi_read", "(repeat 8 (adv 5)", "(repeat 7 (adv 5)"), ("lcd8080", "(shr d 8)", "(shr d 9)"),
    ("lcd8080", "(set WR 0) (adv 10)", "(set WR 0) (adv 2)"), ("wiegand_tx", "(let p 1)", "(let p 0)"),
    ("wiegand_tx", "(adv 3000)", "(adv 1000)"), ("uart_duplex", "(set TX (and p 1))", "(set TX 1)"),
])
def test_a_wrong_solution_fails(name, old, new):
    texts = [t.replace(old, new) for t in TEXT[name]]
    assert texts != TEXT[name]
    try:
        assert not play(name, [parse(t) for t in texts])
    except ProtocolError:
        pass


# The generator's measurements, its assembler, and the improver, which runs a design's own programs.
VISIBLE_ONLY = {"gen/measure.py", "gen/asm.py", "asicgen/improver.py"}


def test_no_agent_can_import_a_hidden_task():
    """Only the evaluator's own package may use the hidden tasks. A few files may use the evaluator: the programming agent,
    which works after a design is frozen, and those in VISIBLE_ONLY, which may name only the other sets."""
    import re
    from pathlib import Path
    for f in Path(hidden.__file__).parent.parent.rglob("*.py"):
        if f.parent.name != "bench" and f.name != "programmer.py":
            if f"{f.parent.name}/{f.name}" in VISIBLE_ONLY:
                assert '"hidden"' not in f.read_text() and "import hidden" not in f.read_text(), f
                continue
            assert not re.search(r"import.*\bhidden\b|\bbench\b.*import|import.*\bbench\b", f.read_text()), f
