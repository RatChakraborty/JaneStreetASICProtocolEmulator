import copy
import json

import pytest

from asicgen import architect, chip, isa
from asicgen.architect import Architect
from asicgen.tio import mine
from asicgen.tio.corpus import PROGRAMS
from asicgen.tio.lang import parse, unparse

BEHAVIOR = "On each rising edge, q takes the value of d. While rst_n is low, q is 0. Latency is one cycle from d to q."
GOOD_CHIP = {
    "modules": [{"name": "stage", "area_budget_um2": 2000, "behavior": BEHAVIOR, "ports": [
        {"name": "clk", "dir": "input"}, {"name": "rst_n", "dir": "input"},
        {"name": "d", "dir": "input", "width": 8}, {"name": "q", "dir": "output", "width": 8}]}],
    "nets": {"mid": 8, "word": 16},
    "instances": [
        {"name": "a", "module": "stage", "connect": {"d": "ui_in", "q": "mid"}},
        {"name": "m", "module": "sram_256x16", "connect": {
            "en": "1'b1", "we": "ena", "addr": "mid", "wdata": "16'd0", "rdata": "word"}},
        {"name": "b", "module": "stage", "connect": {"d": "word[7:0]", "q": "uo_out"}},
        {"name": "c", "module": "stage", "connect": {"d": "word[15:8]", "q": "uio_out"}},
        {"name": "e", "module": "stage", "connect": {"d": "uio_in", "q": "uio_oe"}}]}
GOOD_ISA = {"fast_loops": True, "instructions": [
    {"name": "eth_byte", "semantics": "(pull R0) (repeat 8 (set P0 (xor (and R0 1) 1)) (adv K0) (set P0 (and R0 1)) "
                                      "(let R0 (shr R0 1)) (adv K0))"}]}


def test_unparse_round_trips():
    for p in PROGRAMS.values():
        assert parse(unparse(("loop", p["prog"]))[6:-1]) == p["prog"]


def test_semantics_parse_to_the_same_pattern_as_mining():
    pat = isa.parse_pattern("(set P0 (and 1 R0)) (let R0 (shr R0 1))")
    assert mine.show(pat) == "(set P0 (and R1 1)) (let R1 (shr R1 1))"


@pytest.mark.parametrize("text", [
    "", "(set P0", "(set R0 1)", "(let R0 (mul R0 2))", "(set P0 x)", "(loop (adv 1))", "(let R0 99999)",
    "(set P0 (and R0 1)))", "(wait P0 R0)", "(repeat 8)", "(system P0)", "()",
    "(let R0 (? R0))", "(let R0 (sel R0 1))", "(set P0 (k 3))"])
def test_bad_semantics_are_rejected_with_a_message(text):
    with pytest.raises(isa.SpecError):
        isa.parse_pattern(text)


def test_an_instruction_can_meet_a_deadline_mining_missed():
    progs = [p for p in mine.load() if p.name == "manchester_tx"]
    assert mine.evaluate(progs, [])["manchester_tx"]["late"] == 6
    m = isa.measure(isa.parse_isa(GOOD_ISA), progs, mine.AreaModel())
    assert m["rows"]["manchester_tx"]["late"] == 0 and m["unused"] == [] and m["area"] > 0


def test_good_chip_passes_and_top_is_generated():
    spec, bad = chip.check(GOOD_CHIP)
    assert not bad
    assert "module tt_um_protocol_emulator" in spec.top and spec.area_um2 == pytest.approx(8000 + chip.SRAM_UM2)


@pytest.mark.parametrize("edit,message", [
    (lambda d: d["instances"][0]["connect"].update(q="word"), "port is 8 bits but word is 16"),
    (lambda d: d["instances"][2]["connect"].update(q="mid"), "more than one driver"),
    (lambda d: d["instances"].pop(4), "uio_oe: bits [0, 1, 2, 3, 4, 5, 6, 7] are used but nothing drives"),
    (lambda d: d["instances"][0]["connect"].pop("d"), "input is not connected, and no output"),
    (lambda d: d["instances"][0]["connect"].update(d="nope"), "not a declared net"),
    (lambda d: d["instances"][2]["connect"].update(d="word[16:9]"), "outside word"),
    (lambda d: d["modules"][0].update(area_budget_um2=200000), "exceeds"),
    (lambda d: d["modules"][0].update(behavior="Registers."), "too short"),
    (lambda d: d["modules"][0]["ports"].pop(0), "clk"),
    (lambda d: d["instances"][0].update(module="ghost"), "not defined"),
    (lambda d: d["nets"].update(ui_in=9), "net ui_in"),
    (lambda d: d["instances"][0]["connect"].update(z="mid"), "no port z"),
    (lambda d: (d["modules"][0]["ports"][3].update(width=8.0), d["instances"][0]["connect"].update(q="fresh")), "bad port direction or width"),
])
def test_chip_limits_are_enforced(edit, message):
    d = copy.deepcopy(GOOD_CHIP)
    edit(d)
    spec, bad = chip.check(d)
    assert spec is None and any(message in b for b in bad), bad


def test_wiring_by_name_needs_no_nets_or_instances():
    clk = [{"name": "clk", "dir": "input"}, {"name": "rst_n", "dir": "input"}]
    mod = lambda name, *ports: {"name": name, "area_budget_um2": 2000, "behavior": BEHAVIOR, "ports": clk + [
        {"name": n, "dir": d, "width": w} for n, d, w in ports]}
    d = {"modules": [mod("a", ("ui_in", "input", 8), ("addr", "output", 8)),
                     mod("b", ("rdata", "input", 16), ("uio_in", "input", 8), ("uo_out", "output", 8), ("uio_out", "output", 8),
                         ("uio_oe", "output", 8))],
         "instances": [{"name": "m", "module": "sram_256x16", "connect": {
             "en": "1'b1", "we": "1'b0", "wdata": "16'd0"}}]}
    spec, bad = chip.check(d)
    assert not bad and sorted(i[1] for i in spec.instances) == ["a", "b", "sram_256x16"]
    d["modules"][0]["ports"][-1]["name"] = "address"
    assert any("no output or net is named addr" in b for b in chip.check(d)[1])
    d["modules"][0]["behavior"] = "Counts."                 # only the cause is reported
    assert not any("module 'a'" in b for b in chip.check(d)[1])


class Fake:
    def __init__(self, *replies):
        self.replies, self.sent = list(replies), []

    def submit(self, jid, model, reqs, **kw):
        assert kw["kernel"] == architect.KERNEL
        self.sent.append(reqs)
        return "ref"

    def wait(self, ref, jid):
        return {"texts": {self.sent[-1][-1]["id"]: self.replies.pop(0)}, "log": {}}


def js(d):
    return f"Analysis.\n```json\n{json.dumps(d)}\n```"


def test_architect_goes_from_isa_to_blocks_with_feedback(tmp_path):
    broken = copy.deepcopy(GOOD_CHIP)
    broken["instances"].pop(4)
    f = Fake(["no json", js({"fast_loops": 1, "instructions": []}), js(GOOD_ISA)], [js(broken)], [js(GOOD_CHIP)],
             [js({"behavior": BEHAVIOR})], [js({"behavior": BEHAVIOR * 5}), "no json"])
    a = Architect("t", f, tmp_path)
    a.start(samples=3, rounds=1)
    a.s["rounds"] = 1
    a.step()
    a.step()
    assert a.s["stage"] == "BLOCKS" and "eth_byte" in f.sent[1][0]["messages"][1]["content"]
    a.s["rounds"] = 2
    a.step()
    assert "nothing drives" in f.sent[2][-1]["messages"][-1]["content"]
    a.step()
    assert a.s["stage"] == "DETAIL" and [r["id"] for r in f.sent[3]] == ["stage"]
    assert "module stage for an engineer" in f.sent[3][0]["messages"][-1]["content"]
    a.step()                                              # the first behavior is too short, so it is asked again
    assert a.s["stage"] == "DETAIL"
    assert a.step() == "DONE" and a.spec()["modules"][0]["behavior"] == BEHAVIOR * 5


def test_prompts_hide_held_out_protocols_and_the_other_track(tmp_path):
    a = Architect("t", Fake(), tmp_path)
    a.start()
    text = json.dumps(a.requests()).lower()
    assert "manchester_tx by 6 clocks" in text
    for word in ("can_tx", "swd", "nec_ir", "four-lane", "four lane", "track b", "autopull"):
        assert word not in text
    c = a.grade(js(GOOD_ISA), "new")
    assert c["ok"] and set(c["held_out"]) == {"can_tx", "swd_request", "nec_ir"}
    assert not any(n in c["feedback"] for n in c["held_out"])
    print(len(text))


def test_final_pick_counts_held_out_protocols(tmp_path):
    general = {"fast_loops": True, "instructions": [
        *GOOD_ISA["instructions"], {"name": "out_lsb", "semantics": "(set P0 (and R0 1)) (let R0 (shr R0 1))"}]}
    a = Architect("t", Fake([js(GOOD_ISA), js(general)], ["none"]), tmp_path)
    a.start(samples=2, rounds=1)
    a.step()
    a.step()
    pool = a.s["pool"]["ISA"]
    assert pool[1]["held_out_cost"] < pool[0]["held_out_cost"]
    assert a.s["chosen"] is not None and a.s["chosen"]["id"] == min(
        pool, key=lambda c: c["cost"] + c["held_out_cost"])["id"]


def test_a_plan_with_the_wrong_structure_ranks_last(tmp_path):
    a = Architect("t", Fake(), tmp_path)
    poor = copy.deepcopy(GOOD_CHIP)
    poor["instances"] = poor["instances"][:1]
    assert a.grade_blocks({"plan": GOOD_CHIP})["cost"] > a.grade_blocks({**GOOD_CHIP, "instances": {}})["cost"] - 1
    assert a.grade_blocks({**GOOD_CHIP, "instances": {}})["cost"] > a.grade_blocks(poor)["cost"]


def test_a_value_that_nothing_reads_is_reported():
    d = json.loads(json.dumps(GOOD_CHIP))
    d["modules"][0]["ports"].append({"name": "sum", "dir": "output", "width": 8})
    for i, x in enumerate(d["instances"]):
        if x["module"] == "stage":
            x["connect"]["sum"] = f"sum{i}"
    d["instances"][-1]["connect"]["d"] = "sum0"
    bad = chip.check(d)[1]
    assert [b.split(":")[0] for b in bad] == ["net sum2", "net sum3", "net sum4", "chip pin uio_in"], bad


def test_descriptions_survive_broken_json():
    from asicgen.architect import behavior_of
    assert behavior_of('```json\n{"behavior": "line one\nline two"}\n```') == "line one\nline two"
    assert behavior_of('```json\n{"behavior": "when op is "add", \\"q\\" is 1"}\n```') == 'when op is "add", "q" is 1'
    assert "reset" in behavior_of('```json\n{"behavior": {"reset": "all 0"}}\n```')
    assert "// high" in behavior_of('```json\n{"behavior": {"reset": "1",  // high\n "x": 2}}\n```')
    assert behavior_of('```json\n{"behavior": {"reset": "1",  // cut off') is None
    assert "reset_values" in behavior_of('```json\n{"reset_values": {"q": 0}, "on_clk": "q = d"}\n```')
    assert behavior_of("```json\n{}\n```") is None
    assert behavior_of("no idea") is None


def test_descriptions_that_contradict_the_plan_go_back(tmp_path):
    from asicgen import architect, chip
    p = lambda n, d, w=1: dict(name=n, dir=d, width=w)
    plan = dict(modules=[dict(name="counter", ports=[p("count_en", "input"), p("tick_count", "output", 8)], behavior="x"),
                         dict(name="deadline", ports=[p("go", "input", 4), p("late", "output")], behavior="x")])
    good = {"counter": "tick_count[7:0] goes up when count_en is 1.", "deadline": "late is 1 when go[3] is 1, a 4-bit value go[4]."}
    full = lambda d: dict(plan, modules=[dict(m, behavior=d[m["name"]]) for m in plan["modules"]])
    assert chip.contradictions(full(good)) == {}
    bad = dict(good, deadline="late compares tick_count with go[5:0], which is in bits 40-44.")
    assert len(chip.contradictions(full(bad))["deadline"]) == 3

    a = Architect("t", Fake(), tmp_path)
    a.start()
    a.s.update(stage="DETAIL", chosen=dict(spec={}), blocks=dict(spec=plan))
    a.s["pool"]["BLOCKS"] = [dict(id="blocks0", spec=plan, ok=True, cost=1.0, feedback="")]
    for _ in range(architect.DETAIL_TRIES):
        a.s["details"] = dict(bad)
        assert a.described() == "DETAIL" and a.missing() == ["deadline"]
    text = a.detail_task("deadline")
    assert "it uses tick_count, which is not one of its ports" in text and good["counter"] in text
    a.s["details"] = dict(bad)
    assert a.described() == "BLOCKS" and "deadline: it uses tick_count" in a.s["pool"]["BLOCKS"][0]["feedback"]
    a.s["details"] = dict(good)
    assert a.described() == "DONE"
