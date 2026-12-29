"""Architect agent: proposes an instruction set, then a chip made of blocks.

    python -m asicgen.architect RUN start|step|show

Stage ISA is scored by compiling the visible protocol programs. Families in HELD_OUT are
never shown or mentioned in feedback. They only count when the final instruction set is
picked, so one that hardwires the visible protocols loses to one that generalizes. Stage BLOCKS must pass the checks in chip.py.
"""
import argparse
import json
import re

from . import chip, hostlink, isa, kaggle
from .contract import ROOT
from .tio import mine
from .tio.corpus import PROGRAMS
from .tio.lang import unparse

HELD_OUT = {"can", "swd", "infrared"}
KERNEL = "asicgen-architect"

RULES = """You are the architect of a protocol emulator chip: a small programmable processor whose
instructions read pins, drive pins and time them to the clock cycle. After fabrication, users write
programs for protocols nobody planned for, so flexibility matters most.
Limits: IHP 130 nm CMOS5L, 32 tiles, 24 digital pins (8 inputs ui_in, 8 outputs uo_out, 8
bidirectional uio), one 60 MHz clock, active-low reset rst_n. Programs live in 256x16 single-port
SRAM macros with one cycle read latency and are loaded by a host through the pins."""

LANGUAGE = """Timed-I/O language, with 16-bit values:
(set P e) drive a pin; (oe P e) drive low if e is 1, release if 0; (let R e) assign a register;
(adv e) advance the deadline by e clocks and wait for it; (wait P k) wait until a pin has level k,
which becomes the new deadline; (pull R) take a value from the host FIFO; (push e) give one to the host;
(repeat e s1 s2 ...); (if e (seq ...) (seq ...)). Expressions: a register, a number, (in P), or (op a b)
with op in add sub and or xor shl shr eq."""

ISA_TASK = """The processor runs one instruction per clock. These base instructions always exist: one per
statement form with simple operands, one per operator in the form (let R0 (op E0 E1)), plus repeat, if
and jump. Each costs one 16-bit word and one clock. Statements between two deadlines must fit in the
clocks between them. An instruction that performs several statements at once does so in one clock, except
that each (adv) or (wait) inside it still waits. An instruction may contain a whole repeat loop, which then
has no overhead.

You may add up to {max} instructions. Write each one's semantics in the language with operands P0..P9
(pin, 3 bits), R0..R9 (register, 3 bits), K0..K9 (constant, 5 bits, larger values cost an extra word) and
E0..E9 (register or 0..7, 4 bits; a computed value costs extra instructions before it). Repeating an operand
name means the same operand. The opcode takes 5 bits, so more than 11 operand bits costs a second word and a
second clock. (and|shr R0 K0) makes an operator selectable for 1 bit.
fast_loops removes the clock spent on closing every loop and costs {loops} um^2.

Cost to minimize, in um^2: area of the added instructions + 110 per word of the average program + 3000 per
clock that any deadline is missed. An instruction only helps where its statements appear in the same order
as in a program.

Programs to support:
{programs}

With base instructions only, these miss deadlines: {late}. Cost is {base:.0f}.

Reply with a short analysis, then one ```json block:
{{"fast_loops": true, "instructions": [{{"name": "out_lsb", "semantics": "(set P0 (and R0 1)) (let R0 (shr R0 1))", "why": "..."}}]}}"""

BLOCKS_TASK = """Your instruction set, which the chip must implement along with the base instructions:
{isa}

Base instructions: {base}

{host}

Split the chip into modules for separate engineers. This step fixes only the modules, their ports and the
wiring. Give each a behavior of two or three sentences, with what it stores, what makes it act and when its
outputs change. The full text of each module is written in the next step. Prefer
6 to 12 modules under 25000 um^2 each. A flip-flop is about 49 um^2 and a 16-bit adder about {adder:.0f}.
The planned total, including {sram:.0f} um^2 per SRAM, must stay under {total:.0f} um^2.

Format, as one ```json block:
{{"modules": [{{"name": "counter", "ports": [{{"name": "clk", "dir": "input"}}, {{"name": "rst_n", "dir": "input"}},
{{"name": "count_en", "dir": "input"}}, {{"name": "count", "dir": "output", "width": 8}}], "behavior": "...",
"area_budget_um2": 5000}}],
"instances": [{{"name": "program_memory", "module": "sram_256x16", "connect": {{"en": "1'b1", "we": "load_we",
"addr": "mem_addr", "wdata": "load_data", "rdata": "instr_word"}}}}]}}

- In this example, load_we, mem_addr and load_data must be outputs of other modules, which a real plan has to
  contain. Use your own modules and names, not those of the example.
- Names are lower case. Every module lists clk and rst_n as inputs.
- Wiring is by port name. An output named count drives the net count, and every input named count reads it, so
  use the same name and width on both sides, and never give two modules an output of the same name. A module
  used several times needs connect with a different net for each output of each copy.
- Every input must be the output of another module or a pin of the chip, and every output must be an input of
  another module or a pin of the chip. Follow each value from where it is computed to where it is used.
- The chip's pins are the nets ui_in[8], uio_in[8] and ena (inputs) and uo_out[8], uio_out[8] and uio_oe[8]
  (outputs). One module should drive all three, with 8-bit outputs of these names, and get the values for
  single pins, such as the host link's MISO, from the others. A module that reads single input pins has the full 8-bit
  input ui_in.
- Each module is used once automatically. List under instances only memories and modules used several times,
  with connect giving a net, a slice such as bus[7:0] or a sized constant such as 4'd0 for each port whose net
  has another name.
- The module sram_256x16 already exists, with ports en, we, addr[8], wdata[16] (inputs) and rdata[16]
  (output, valid the cycle after en). Use it for programs, but do not define it."""

DETAIL_TASK = """The instruction set:
{isa}

Base instructions: {base}

{host}

The chip is split into these modules, wired by port name:
{plan}

Write the full behavior of the module {name} for an engineer who sees only this text and the port list. State
the reset value of every output and stored value, what happens on each rising edge of clk, which condition wins
when several hold, how many clocks each response takes, and the exact encoding of every field it reads or
drives. It must agree with the modules around it. Do not write RTL.

Reply with one ```json block: {{"behavior": "..."}}"""
DETAIL_AGAIN = """

These modules around it are already described in full, and yours has to agree with their encodings and timing:
{others}

Your earlier description of {name} was refused:
{problems}

{old}

Write it again. Use only the ports listed for {name}, within their widths."""
DETAIL_TRIES, REPLANS = 3, 2              # rewrites of contradicting descriptions, then new plans
DETAIL_MIN = 400                          # characters, below which a behavior cannot be exact

ASK_FIX = ("Improve the proposal using these measurements. Reply with a short analysis of what to change, then "
           "the complete corrected ```json block.")


def extract_json(text):
    """Last JSON object in a code block, or the last one in the text."""
    for b in reversed(re.findall(r"```(?:json)?\s*\n(.*?)```", text, re.S) or [text[text.find("{"):]]):
        try:
            d = json.loads(b, strict=False)         # line breaks inside a string are fine here
            if isinstance(d, dict):
                return d
        except ValueError:
            continue
    return None


def behavior_of(text):
    """The module description in a reply, also when the model broke the JSON with quotes or gave a structure for the text."""
    d = extract_json(text) or {}
    # Some replies give the whole description as the object itself, without the "behavior" label around it.
    b = d["behavior"] if "behavior" in d else d or None
    if b is None and (m := re.search(r'"behavior"\s*:\s*"(.*)"\s*\}', text, re.S)):
        b = m[1].replace("\\n", "\n").replace('\\"', '"')
    if b is None and (m := re.search(r'"behavior"\s*:\s*(\{.*\})\s*\}\s*```', text, re.S)):
        b = m[1]                             # a complete structure with comments, which an engineer can still read
    if isinstance(b, (dict, list)):
        b = json.dumps(b, indent=1)
    return b if isinstance(b, str) else None


class Architect:
    def __init__(self, name, backend=kaggle, root=ROOT / "runs", area=None):
        self.name, self.backend, self.path = name, backend, root / name / "architect.json"
        self.s = json.loads(self.path.read_text()) if self.path.exists() else None
        progs = mine.load()
        self.visible = [p for p in progs if p.family not in HELD_OUT]
        self.hidden = [p for p in progs if p.family in HELD_OUT]
        self.area = area or mine.AreaModel()

    def start(self, model=kaggle.CODER_32B, samples=8, rounds=3, parents=3):
        if self.s:
            raise RuntimeError("run exists")
        self.s = dict(model=model, samples=samples, rounds=rounds, parents=parents, stage="ISA", round=0,
                      job=None, jobs=[], pool={"ISA": [], "BLOCKS": []}, chosen=None)
        self.save()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.s, indent=1) + "\n")

    # ---- stage prompts and grading

    def task(self):
        if self.s["stage"] == "ISA":
            rows = mine.evaluate(self.visible, [])
            text = ISA_TASK.format(
                max=mine.MAX_EXTRA, loops=round(self.area(mine.FAST_LOOPS)),
                programs="\n".join(f"{p.name}: {unparse(('loop', p.prog))[6:-1]}" for p in self.visible),
                late=", ".join(f"{n} by {r['late']} clocks" for n, r in rows.items() if r["late"]),
                base=mine.objective(rows, 0))
            return f"{LANGUAGE}\n\n{text}"
        best = self.s["chosen"]
        if self.s["stage"] == "DETAIL":
            raise RuntimeError("DETAIL has one task per module")
        return LANGUAGE + "\n\n" + BLOCKS_TASK.format(
            host=hostlink.TEXT,
            isa=json.dumps(best["spec"], indent=1), base="; ".join(mine.show(p) for p in mine.BASE.values()),
            adder=780, sram=chip.SRAM_UM2, total=chip.FILL * chip.TILE_UM2)

    def detail_task(self, name):
        plan = self.s["blocks"]["spec"]
        rows = [f"- {m['name']}: " + ", ".join(
            f"{p['dir']} {p['name']}[{p.get('width', 1)}]" for p in m["ports"] if p["name"] not in ("clk", "rst_n"))
            + f". {m['behavior']}" for m in plan["modules"]]
        rows += [f"- instance {json.dumps(i)}" for i in plan.get("instances", [])]
        text = LANGUAGE + "\n\n" + DETAIL_TASK.format(
            isa=json.dumps(self.s["chosen"]["spec"], indent=1), base="; ".join(mine.show(p) for p in mine.BASE.values()),
            host=hostlink.TEXT, plan="\n".join(rows), name=name)
        if name in self.s.get("contradicted", {}):
            c = self.s["contradicted"][name]
            text += DETAIL_AGAIN.format(
                name=name, problems="\n".join("- " + x for x in c["problems"][:20]), old=c["text"][:4000],
                others="\n\n".join(f"{n}:\n{t[:2500]}" for n, t in self.s["details"].items())[:12000] or "none")
        return text

    def described(self):
        """What to do once every module has a description: accept, rewrite the ones that contradict the ports, or plan again."""
        s = self.s
        bad = chip.contradictions(self.spec())
        if not bad:
            return "DONE"
        s["tries"] = s.get("tries", 0) + 1
        s.setdefault("contradictions", []).append(bad)
        if s["tries"] <= DETAIL_TRIES:
            s["contradicted"] = {n: dict(problems=p, text=s["details"].pop(n)) for n, p in bad.items()}
            return "DETAIL"
        if s.get("replans", 0) >= REPLANS:
            return "FAILED"
        # The plan itself lacks connections. It goes back with what its engineers would have needed.
        s["replans"], s["tries"], s["contradicted"] = s.get("replans", 0) + 1, 0, {}
        note = ("The plan passed the wiring checks, but its modules could not be described with their ports. Add the missing ports and "
                "connections, or move the work to the module that has them.\n" + "\n".join(
                    f"- {n}: " + "; ".join(p[:8]) for n, p in bad.items()))
        for c in s["pool"]["BLOCKS"]:
            if c["ok"]:
                c.update(ok=False, cost=500 + sum(map(len, bad.values())), feedback=note)
        return "BLOCKS"

    def missing(self):
        """Modules of the plan that still lack an exact behavior."""
        return [m["name"] for m in self.s["blocks"]["spec"]["modules"] if m["name"] not in self.s["details"]]

    def grade_isa(self, d):
        m = isa.measure(isa.parse_isa(d), self.visible, self.area)
        lines = [f"Cost {m['cost']:.0f} with {m['area']:.0f} um^2 of added hardware."]
        lines += [f"instruction {n}: {a:.0f} um^2" + (", never used by any program" if n in m["unused"] else "")
                  for n, a in m["areas"].items()]
        lines += [f"program {n}: {r['words']} words, " + (f"{r['late']} clocks LATE" if r["late"] else "on time")
                  for n, r in m["rows"].items()]
        held = mine.evaluate(self.hidden, list(isa.parse_isa(d).values()))
        return dict(cost=m["cost"], ok=True, feedback="\n".join(lines),
                    late=[n for n, r in m["rows"].items() if r["late"]],
                    words=sum(r["words"] for r in m["rows"].values()),
                    held_out_cost=mine.objective(held, 0),
                    held_out={n: dict(words=r["words"], late=r["late"]) for n, r in held.items()})

    def grade_blocks(self, d):
        spec, bad = chip.check(d, min_behavior=60)
        if bad:
            # A reply without the right structure is reported as one problem, but it is the worst kind.
            shape = 1000 if not isinstance(d.get("modules"), list) or bad[0].startswith("the spec needs") else 0
            return dict(cost=1e6 + shape + len(bad), ok=False, feedback="\n".join(bad[:40]))
        return dict(cost=spec.area_um2, ok=True, feedback=f"All checks pass. Planned area {spec.area_um2:.0f} um^2.")

    def grade(self, text, parent):
        d = extract_json(text)
        base = dict(parent=parent, round=self.s["round"], spec=d)
        if d is None:
            return dict(base, cost=1e9, ok=False, feedback="No valid JSON block in the reply.")
        try:
            return dict(base, **(self.grade_isa if self.s["stage"] == "ISA" else self.grade_blocks)(d))
        except isa.SpecError as e:
            return dict(base, cost=1e8, ok=False, feedback=str(e))

    # ---- loop

    def requests(self):
        s, first = self.s, [{"role": "system", "content": RULES}]
        if s["stage"] == "DETAIL":
            return [kaggle.request(n, [first[0], {"role": "user", "content": self.detail_task(n)}], n=2, temperature=0.4,
                                   max_tokens=2500) for n in self.missing()]
        first.append({"role": "user", "content": self.task()})
        limit = 3500 if s["stage"] == "ISA" else 9000
        parents, seen = [], set()
        for c in sorted(s["pool"][s["stage"]], key=lambda c: c["cost"]):
            if c["spec"] and c["feedback"] not in seen:
                seen.add(c["feedback"])
                parents.append(c)
        parents = parents[:s["parents"]]
        # Part of every round starts fresh, so one early idea does not take over.
        fresh = s["samples"] if not parents else max(1, s["samples"] // 4)
        reqs = [kaggle.request("new", first, n=fresh, max_tokens=limit)]
        for p in parents:
            msgs = [*first, {"role": "assistant", "content": f"```json\n{json.dumps(p['spec'])}\n```"},
                    {"role": "user", "content": f"{p['feedback'][:5000]}\n\n{ASK_FIX}"}]
            reqs.append(kaggle.request(p["id"], msgs, n=max(1, (s["samples"] - fresh) // len(parents)),
                                       temperature=0.7, max_tokens=limit))
        return reqs

    def step(self):
        s = self.s
        if s["stage"] in ("DONE", "FAILED"):
            return s["stage"]
        if s["job"]:
            d = self.backend.wait(s["job"]["ref"], s["job"]["id"])
            detail = s["stage"] == "DETAIL"
            pool = [] if detail else s["pool"][s["stage"]]
            for parent, texts in d["texts"].items():
                for t in texts:
                    if detail:
                        b = behavior_of(t)
                        # The longer of the two answers leaves less to guess.
                        if b and len(b) >= max(DETAIL_MIN, len(s["details"].get(parent, "")) + 1):
                            s["details"][parent] = b
                        elif not b or len(b) < DETAIL_MIN:
                            s.setdefault("refused", {}).setdefault(parent, []).append(t)
                        continue
                    pool.append(dict(self.grade(t, parent), id=f"{s['stage'].lower()}{len(pool)}", text=t))
            s["jobs"].append(dict(id=s["job"]["id"], log=d["log"]))
            s["job"], s["round"] = None, s["round"] + 1
            good = [c for c in pool if c["ok"]]
            if detail:
                s["stage"] = self.described() if not self.missing() else "DETAIL" if s["round"] < s["rounds"] else "FAILED"
                if s["stage"] == "BLOCKS":
                    s["round"] = 0
            elif s["round"] >= s["rounds"] or s["stage"] == "BLOCKS" and good:
                if not good:
                    s["stage"] = "FAILED"
                elif s["stage"] == "ISA":
                    s["chosen"] = min(good, key=lambda c: c["cost"] + c["held_out_cost"])
                    s["stage"], s["round"] = "BLOCKS", 0
                else:
                    s["blocks"] = min(good, key=lambda c: c["cost"])
                    s["stage"], s["round"], s["details"] = "DETAIL", 0, {}
            self.save()
            if s["stage"] in ("DONE", "FAILED"):
                return s["stage"]
        jid = f"{self.name}-{s['stage'].lower()}-r{s['round']}"
        reqs = self.requests()
        s["job"] = dict(id=jid, ref=self.backend.submit(jid, s["model"], reqs, context=16384, seed=s.get("seed", 0) + s["round"],
                                                        kernel=KERNEL))
        self.save()
        return f"submitted {jid} with {sum(r['n'] for r in reqs)} samples"

    def spec(self):
        """The finished block plan, with every module's full behavior."""
        d = json.loads(json.dumps(self.s["blocks"]["spec"]))
        for m in d["modules"]:
            m["behavior"] = self.s["details"][m["name"]]
        return d

    def show(self):
        print("stage", self.s["stage"], "round", self.s["round"])
        for stage, pool in self.s["pool"].items():
            for r in sorted({c["round"] for c in pool}):
                cs = [c for c in pool if c["round"] == r]
                ok = [c for c in cs if c["ok"]]
                print(f"  {stage} round {r}: {len(ok)}/{len(cs)} valid"
                      + (f", best cost {min(c['cost'] for c in ok):.0f}" if ok else ""))
        b = self.s["chosen"] or min((c for c in self.s["pool"]["ISA"] if c["ok"]), key=lambda c: c["cost"], default=None)
        if b:
            print(f"  best ISA {b['id']}: cost {b['cost']:.0f}, {b['words']} words, late {b['late']}, held out {b['held_out']}")


def recheck(arch):
    """Apply the check for contradictions to a run that finished before it existed."""
    s = arch.s
    if s["stage"] == "DONE":
        s["stage"], s["round"] = arch.described(), 0
        arch.save()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("action", choices=["start", "step", "show", "recheck"])
    ap.add_argument("--samples", type=int, default=8)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--model", default=kaggle.CODER_32B)
    a = ap.parse_args()
    arch = Architect(a.run)
    if a.action != "start" and not arch.s:
        ap.error(f"there is no run named {a.run}")
    if a.action == "start":
        arch.start(a.model, samples=a.samples, rounds=a.rounds)
    if a.action == "recheck":
        recheck(arch)
    elif a.action != "show":
        print(arch.step())
    arch.show()


if __name__ == "__main__":
    main()
