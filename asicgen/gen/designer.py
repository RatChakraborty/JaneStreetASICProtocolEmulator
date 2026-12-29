"""Track C's design agent: a model proposes design tables, and the generated chips' measurements answer it.

    python -m asicgen.gen.designer RUN start [--model NAME] [--samples N] [--rounds N]
    python -m asicgen.gen.designer RUN step|show

The model sees the training protocols except the held-out families, which only count when the final table is picked. It is told
neither the tables that the instruction search found nor anything about the other tracks' designs.
"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor

from .. import isa, kaggle, model_test
from ..architect import HELD_OUT, LANGUAGE, RULES, extract_json
from ..contract import ROOT
from ..tio import mine
from ..tio.corpus import PROGRAMS
from ..tio.lang import unparse
from . import measure, table

KERNEL = "asicgen-designer"
SRAM_UM2, HOST_UM2, ROOM_UM2 = 28127, 12000, 560000   # room: what fits next to four memories at a routable density
LATE_PS = 9000                                         # more logic delay than this did not survive layout at 16.6 ns
WORD_UM2, FAIL_UM2 = 110, 15000
QUEUE_UM2 = {4: 5724, 8: 11336}                          # one queue of that depth, and a lane has two

TASK = """You choose the design table of the processor. A generator turns the table into the chip and a compiler that covers programs
with the fewest instruction words, so you never write Verilog or programs. The table:

- lanes: 1 to 4. Each lane is a processor with its own 256-word program memory. Several lanes let the chip run several protocols, or
  both directions of one, at the same time.
- fast_loops: true adds loops without a closing instruction, two deep.
- pin_slots: 8 or 16, the number of different pins that one lane's program can use.
- fifo: 4 or 8, the depth of each lane's two queues from and to the host. One of 4 takes {q4} um^2 and one of 8 takes {q8}.
- small: 7 different constants that fit into an E operand. Any other constant in an E operand costs one more word.
- instructions: added instructions, up to {room}, written in the language with operands P0.. (pin, {pbits} bits), R0.. (register, 3 bits),
  K0.. (constant 0 to 30, 5 bits, larger ones cost one more word) and E0.. (register or small constant, 4 bits; a computed value costs
  instructions before it). A word has a 5-bit opcode and 11 operand bits. Operands that do not fit go to a second word.

How time works: an instruction takes one clock per word. In the clock of its last word it does everything up to its first (adv) or
(wait), all at once, and then holds until that deadline or level. (adv e) counts from the deadline before it, so the work between
two deadlines is hidden as long as it takes fewer clocks than the distance between them. (and|shr R0 K0) makes an operator
selectable for 1 bit. An added instruction is used only where its statements appear in the same order as in a program. An
instruction with several statements saves words and clocks. The compiler matches the text of the statements, not their effect.

These base instructions always exist: {base}; and jump, halt, repeat, branch if zero.

Training programs, in the language:
{programs}

After fabrication, users write programs for protocols that are not in this list, so instructions have to be useful in general.

Cost to minimize, in um^2: area of one lane with its two queues + {word} per program word on average + {fail} per training program that fails on the
generated chip + 20 per ps of logic delay beyond {late}. The whole chip, with {sram} per lane's memory, has to stay under {space}.
Among designs within that limit more lanes are better, and each lane beyond the first counts as -20000.

With no added instructions the result is:
{first}

Think about which statement sequences repeat across different protocols and where programs run out of clocks. Reply with a short
analysis, then one ```json block with the complete table. A few changes that you finish count for more than a full search, so do
not work out every program by hand: the tools measure your table, and you can improve it in the next round.
{{"lanes": 1, "fast_loops": true, "pin_slots": 8, "fifo": 4, "small": [0, 1, 2, 4, 6, 7, 8],
"instructions": [{{"name": "out_lsb", "semantics": "(set P0 (and R0 1)) (let R0 (shr R0 1))"}}]}}"""


TOKENS = 32000         # with 16000, the first round spent everything on reasoning and gave no table


def seen(names):
    return [n for n in names if PROGRAMS[n]["family"] not in HELD_OUT]


def grade(d):
    """Cost and feedback for one table. The held-out programs are kept apart and never mentioned."""
    d = {k: v for k, v in d.items() if k in table.DEFAULT}
    d["instructions"] = [{k: i.get(k) for k in ("name", "semantics")} if isinstance(i, dict) else i for i in d.get("instructions", [])]
    try:
        m = measure.measure(d, workers=2)
    except isa.SpecError as e:
        return dict(ok=False, cost=1e8, table=d, feedback=f"The table is not valid: {e}")
    if not m["ok"]:
        return dict(ok=False, cost=1e7, table=d, feedback="The generated lane does not synthesize: " + m["log"][-500:])
    t = table.Table(d)
    lane = m["lane_um2"] + 2 * QUEUE_UM2[t.d["fifo"]]
    chip = t.lanes * (lane + SRAM_UM2) + HOST_UM2
    shown = seen(PROGRAMS)

    def cost(names):
        have = [m["words"][n] for n in names if n in m["words"]]
        return (lane + WORD_UM2 * sum(have) / max(1, len(have)) + FAIL_UM2 * sum(n in m["failed"] for n in names)
                + 20 * max(0, m["logic_ps"] - LATE_PS) - 20000 * (t.lanes - 1) + 1e6 * (chip > ROOM_UM2))
    lines = [f"Cost {cost(shown):.0f}. One lane {m['lane_um2']} um^2 and {2 * QUEUE_UM2[t.d["fifo"]]} for its queues, logic delay {m['logic_ps']} ps, whole chip about {chip} um^2"
             + (", which does not fit." if chip > ROOM_UM2 else ".")]
    lines += [f"program {n}: {m['words'].get(n, '-')} words, " + (f"FAILS: {m['failed'][n][:200]}" if n in m["failed"] else "passes")
              for n in shown]
    idle = unused(t)
    if idle:
        lines.append("Never used by any program: " + ", ".join(idle))
    hidden = [n for n in PROGRAMS if n not in shown]
    return dict(ok=True, cost=round(cost(shown)), table=d, feedback="\n".join(lines), measured={k: v for k, v in m.items() if k != "log"},
                held_out_cost=round(cost(hidden)))


def unused(t):
    jobs, _ = measure.programs(t, {n: [PROGRAMS[n]["prog"]] for n in seen(PROGRAMS)}, "visible")
    ops = {w >> 11 for j in jobs.values() for w in j["image"]}     # data words may hide an unused one, which is harmless
    return [i["name"] for i in t.d["instructions"] if t.instrs[i["name"]].code not in ops]


class Designer:
    def __init__(self, name, backend=kaggle, root=ROOT / "runs"):
        self.name, self.backend, self.path = name, backend, root / name / "designer.json"
        self.s = json.loads(self.path.read_text()) if self.path.exists() else None

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.s, indent=1) + "\n")

    def start(self, model="qwen4-35b", samples=8, rounds=5, parents=3):
        if self.s:
            raise RuntimeError("run exists")
        base = grade({})
        self.s = dict(model=model, samples=samples, rounds=rounds, parents=parents, round=0, job=None, jobs=[], base=base, pool=[])
        self.save()

    def task(self):
        return LANGUAGE + "\n\n" + TASK.format(
            room=32 - len(table.Table({}).instrs) - 4, pbits="3 or 4", base="; ".join(mine.show(p) for p in mine.BASE.values()),
            programs="\n".join(f"{n}: {unparse(('loop', PROGRAMS[n]['prog']))[6:-1]}" for n in seen(PROGRAMS)),
            word=WORD_UM2, q4=QUEUE_UM2[4], q8=QUEUE_UM2[8], fail=FAIL_UM2, late=LATE_PS, sram=SRAM_UM2, space=ROOM_UM2, first=self.s["base"]["feedback"])

    def requests(self):
        first = [{"role": "system", "content": RULES}, {"role": "user", "content": self.task()}]
        best, told = [], set()
        for c in sorted(self.s["pool"], key=lambda c: c["cost"]):
            if c["table"] and c["feedback"] not in told and len(best) < self.s["parents"]:
                told.add(c["feedback"])
                best.append(c)
        fresh = self.s["samples"] if not best else max(1, self.s["samples"] // 4)
        out = [kaggle.request("new", first, temperature=1.0, max_tokens=TOKENS)] * fresh
        for k in range(self.s["samples"] - fresh):
            c = best[k % len(best)]
            out.append(kaggle.request(c["id"], [
                *first, {"role": "assistant", "content": f"```json\n{json.dumps(c['table'])}\n```"},
                {"role": "user", "content": f"Measured on the generated chip:\n{c['feedback']}\n\nImprove the table. Say briefly what you "
                 "change and why, then give the complete table as one ```json block."}], temperature=1.0, max_tokens=TOKENS))
        return out

    def step(self):
        s = self.s
        if s["job"]:
            d = self.backend.wait(s["job"]["ref"], s["job"]["id"], limit_s=12000)
            texts = [(parent, t) for parent, ts in d["texts"].items() for t in ts]
            with ThreadPoolExecutor(2) as ex:
                rows = list(ex.map(lambda x: self.judge(x[1]), texts))
            for (parent, t), r in zip(texts, rows):
                s["pool"].append(dict(r, id=f"t{len(s['pool'])}", parent=parent, round=s["round"], text=t[-3000:]))
            s["jobs"].append(dict(id=s["job"]["id"], log=d["log"]))
            s["job"], s["round"] = None, s["round"] + 1
            self.save()
        if s["round"] >= s["rounds"]:
            good = [c for c in s["pool"] if c["ok"]]
            if good:
                s["chosen"] = min(good, key=lambda c: c["cost"] + c["held_out_cost"])["id"]
                self.save()
            return "finished"
        jid, m = f"{self.name}-r{s['round']}", model_test.MODELS[s["model"]]
        ref = self.backend.submit_gguf(jid, m["repo"], m["revision"], m["files"], self.requests(), m["template"], kernel=KERNEL, context=TOKENS + 10000,
                                       slots=3, seed=s.get("seed", 0) + s["round"], limit_s=9000, thinking=TOKENS - 8000)
        s["job"] = dict(id=jid, ref=ref)
        self.save()
        return f"submitted {jid}"

    @staticmethod
    def judge(text):
        d = extract_json(text)
        if d is None:
            return dict(ok=False, cost=1e9, table=None, feedback="No valid JSON block in the reply.")
        try:
            return grade(d)
        except (TypeError, ValueError, KeyError, AttributeError) as e:
            return dict(ok=False, cost=1e8, table=None, feedback=f"The table has a wrong form: {e!r}")

    def show(self):
        s = self.s
        print("base", s["base"]["cost"], "held out", s["base"]["held_out_cost"])
        for c in sorted(s["pool"], key=lambda c: c["cost"])[:12]:
            print(f"  {c['id']:4} round {c['round']} cost {c['cost']:.0f}", f"held out {c['held_out_cost']} lanes {c['table'].get('lanes', 1)} "
                  f"{c['measured']['passed']}/{c['measured']['of']} {c['measured']['total_words']} words {c['measured']['lane_um2']} um^2"
                  if c["ok"] else c["feedback"][:120])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("action", choices=["start", "step", "show"])
    ap.add_argument("--model", default="qwen4-35b", choices=model_test.MODELS)
    ap.add_argument("--samples", type=int, default=8)
    ap.add_argument("--rounds", type=int, default=5)
    a = ap.parse_args()
    des = Designer(a.run)
    if a.action != "start" and not des.s:
        ap.error(f"there is no run named {a.run}")
    if a.action == "start":
        des.start(a.model, a.samples, a.rounds)
    if a.action != "show":
        print(des.step())
    else:
        des.show()
