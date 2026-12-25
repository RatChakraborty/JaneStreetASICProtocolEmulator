from asicgen.tio import mine
from asicgen.tio.lang import parse


def body(t):
    return parse(t)[1:]


def test_anti_unify_shares_operands_and_keeps_agreeing_constants():
    a, b = body("(set TX (and d 1)) (let d (shr d 1))"), body("(set DO (and q 1)) (let q (shr q 1))")
    t = {}
    pat = mine.canonical(tuple(mine.anti_unify(x, y, t) for x, y in zip(a, b)))
    assert mine.show(pat) == "(set P0 (and R1 1)) (let R1 (shr R1 1))"
    assert mine.match_window(pat, a) and mine.match_window(pat, b)
    assert mine.match_window(pat, body("(set TX (and d 1)) (let e (shr d 1))")) is None


def test_computed_operand_is_only_allowed_before_side_effects():
    pat = (("let", ("?", "R", 0), ("?", "E", 1)), ("set", ("?", "P", 2), ("?", "E", 3)))
    assert mine.match_window(pat, body("(let d (shr d 1)) (set TX d)")) is not None
    assert mine.match_window(pat, body("(let d (shr d 1)) (set TX (and d 1))")) is None


def test_long_constants_cost_an_extra_word():
    assert mine.operand_words([("E", ("k", 7))]) == 1
    assert mine.operand_words([("E", ("k", 521))]) == 2


def test_base_set_covers_corpus_and_timing_is_checked():
    progs = {p.name: p for p in mine.load()}
    rows = mine.evaluate(list(progs.values()), [])
    assert rows["uart_tx"]["late"] == 0
    assert rows["manchester_tx"]["late"] > 0
    # Hand count of the loop body in uart_tx: every statement is charged once per pass.
    words, charge, _ = progs["uart_tx"].compile(mine.BASE.values())
    assert words == sum(charge.values())


def test_one_pattern_covering_a_loop_replaces_its_instructions():
    p = next(p for p in mine.load() if p.name == "manchester_tx")
    loop = p.prog[2][1]
    pat = mine.lift((loop[2],))
    words, charge, uses = p.compile([*mine.BASE.values(), pat])
    assert uses[pat] == 1 and p.late(charge)[0] < mine.evaluate([p], [])["manchester_tx"]["late"]


def test_datapath_matches_statement_semantics():
    rtl, _, stats = mine.datapath(mine.lift(body("(set TX (and d 1)) (let d (shr d 1)) (adv 3) (set TX 1)")))
    assert stats["phases"] == 2 and "n1 = (n1 >> k2[3:0])" in rtl


def test_operators_merge_and_match_consistently():
    a, b = body("(let d (shl d 1))"), body("(let d (shr d 1))")
    pat = mine.canonical((mine.anti_unify(a[0], b[0], {}, sel=True),))
    assert mine.show(pat) == "(let R0 (shl|shr R0 1))"
    assert mine.match_window(pat, a) and mine.match_window(pat, b)
    assert mine.match_window(pat, body("(let d (and d 1))")) is None


def test_fast_loops_remove_loop_overhead():
    p = next(p for p in mine.load() if p.name == "uart_tx")
    words, _, _ = p.compile(mine.BASE.values())
    fast, charge, _ = p.compile([*mine.BASE.values(), mine.FAST_LOOPS])
    assert words - fast == 2 and all(v == 0 for k, v in charge.items() if k[-1] == "next")
