"""The chip improver: a small language model rewrites the modules of a finished chip to make it smaller or faster.

    python -m asicgen.improver RUN start DESIGN_DIR [--model qwen4-35b] [--samples 12] [--rounds 3]
    python -m asicgen.improver RUN step|show
    python -m asicgen.improver RUN write OUT_DIR      the improved chip as a design directory for the layout flow

The model sees one module, what it costs, and which signals its slowest path runs through. A rewrite counts only if a
formal proof shows that it behaves the same in every clock. Then the whole chip is synthesized with it. The best rewrites that
make the chip better are combined, the chip's own programs run on the result, and the next round starts from there.
A rewrite may restructure logic but not change what happens in which clock, so programs and manuals stay valid.
"""
import argparse
import collections
import json
import os
import re
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import coder, harness, kaggle, model_test, synth
from .contract import ROOT

KERNEL = "asicgen-improver"
SRAM = ("(* blackbox *) module sram_256x16 (input wire clk, rst_n, en, we, input wire [7:0] addr, input wire [15:0] wdata, "
        "output wire [15:0] rdata); endmodule\n")
TOKENS, THINK = 34000, 22000              # reasoning, and room for a complete module after it
WORSE = 0.5                               # percent by which area or delay may get worse in return for the other
WORKERS = 3                               # whole-chip syntheses at a time

RULES = """You improve the Verilog of a finished chip in a 130 nm process. You rewrite one module so that the chip gets smaller, faster, or both.

A formal proof compares your module with the original. Your version is thrown away unless it behaves the same in every clock:
- Keep the module name, all ports and all parameters, and define no other module.
- Keep every register under its name, with the same value in every clock and the same asynchronous reset. You may leave out a
  register only if it is redundant. Do not add registers, move logic across a clock edge, or change an encoding.
- Keep instances of other modules, with their names and parameters.
- Everything between the registers is yours to restructure: share adders and shifters, merge multiplexers, simplify decoding, compute
  late signals earlier or in parallel, use one-hot selection, or drop logic whose result does not matter.
- Write no x or z values, no casex or casez, and no attributes.

The synthesis tool already removes duplicate logic, unused logic and constant inputs, and it balances small pieces of logic. What
it does not find are changes that need an understanding of the design, such as two operations that never happen in the same clock and can share
hardware, or a slow selection that can move behind a fast one.
Answer with one ```verilog block that holds the complete module."""


# ---- measuring

def name_of(rtl):
    """The module in a file. Every file of a design holds one."""
    names = re.findall(r"^\s*module\s+(\w+)", harness.strip_comments(rtl), re.M)
    if len(names) != 1:
        raise ValueError(f"expected one module, found {len(names)}")
    return names[0]


def read(design):
    return {name_of(f.read_text()): f.read_text() for f in sorted(Path(design).glob("*.sv"))}


def top_of(modules):
    """The module that no other one instantiates."""
    code = {n: harness.strip_comments(t) for n, t in modules.items()}
    tops = [n for n in modules if not any(re.search(rf"\b{n}\b\s*(#\s*\(|\w+\s*\()", c) for m, c in code.items() if m != n)]
    if len(tops) != 1:
        raise ValueError(f"expected one top module, found {tops}")
    return tops[0]


def chip(modules):
    """Area without memories and slowest path of the whole chip, before layout."""
    r = synth.synthesize("\n".join(modules.values()) + "\n" + SRAM, top_of(modules), timeout=300)
    return dict(ok=r.ok, area=round(r.area_um2), delay=round(r.delay_ps), log=r.log[-1500:])


def cost(m, base):
    """Mean of area and delay in percent of the original chip."""
    return 50 * (m["area"] / base["area"] + m["delay"] / base["delay"])


def better(m, now, base):
    return bool(m["ok"] and cost(m, base) < cost(now, base) - 0.02
                and m["area"] <= now["area"] * (1 + WORSE / 100) and m["delay"] <= now["delay"] * (1 + WORSE / 100))


def _yosys(files, script, timeout):
    with tempfile.TemporaryDirectory() as td:
        for n, t in files.items():
            Path(td, n).write_text(t)
        r = synth._yosys(script, td, timeout)
        out = {f.name: f.read_text() for f in Path(td).glob("*.json")}
    return r.returncode, r.stdout + r.stderr, out


def anatomy(name, modules):
    """Where the module's logic is, by source line, and the named signals along its longest path."""
    others = "\n".join(t for n, t in modules.items() if n != name) + SRAM
    code, log, out = _yosys({"dut.sv": modules[name], "others.sv": others},
                            f"read_verilog -sv dut.sv; read_verilog -sv -lib others.sv; synth -flatten -top {name} -run begin:fine; "
                            f"expose -evert {name}/c:*; techmap; opt; write_json gates.json; ltp -noff", 120)
    if code:
        raise RuntimeError(log[-2000:])
    lines, gates = modules[name].splitlines(), collections.Counter()
    for c in json.loads(out["gates.json"])["modules"][name]["cells"].values():
        at = re.findall(r"dut\.sv:(\d+)", c["attributes"].get("src", ""))
        if at and "DFF" not in c["type"]:
            gates[int(at[0])] += 1
    total = sum(gates.values()) or 1
    path = []
    for _, sig in re.findall(r"^\s+(\d+): \\([\w.\[\]]+(?: \[\d+\])?)", log.split("Longest topological path")[-1], re.M):
        if sig not in path:
            path.append(sig.replace(" ", ""))
    top = "\n".join(f"- {100 * n / total:.0f}% line {k}: {lines[k - 1].strip()[:110]}" for k, n in gates.most_common(14))
    return f"Share of the logic gates before optimization, by source line:\n{top}\nSignals along the longest path: {' -> '.join(path) or 'unnamed'}"


# ---- checking

def _prepare(file, name, design):
    """One design for the comparison. Instances of other modules are cut out and their pins become ports."""
    return (f"read_verilog -sv {file}; read_verilog -sv -lib others.sv; hierarchy -check -top {name}; proc; check -assert; "
            f"select -assert-none t:$dlatch t:$_DLATCH_* t:$adlatch; opt_clean; write_json {design}_cells.json; "
            f"memory -nomap; memory_map; opt -full; expose -evert {name}/c:*; async2sync; opt_clean; write_json {design}.json; "
            f"rename {name} {design}; design -stash {design}; ")


def _shape(cells):
    """What the comparison cannot see: instances with their parameters, and register bits by reset."""
    inst, plain = {}, 0
    for n, c in cells.items():
        if not c["type"].startswith("$"):
            inst[n] = (c["type"].split("\\")[-1], json.dumps(c["parameters"], sort_keys=True))
        elif re.search(r"dff", c["type"]) and not re.search(r"adff|aldff", c["type"]):
            plain += int(c["parameters"]["WIDTH"], 2)
    return inst, plain


def same(old, new, name, others="", timeout=240):
    """None if both versions of a module are proven to behave the same, or the reason why not."""
    files = {"old.sv": old, "new.sv": new, "others.sv": others + SRAM}
    prepare = _prepare("old.sv", name, "gold") + _prepare("new.sv", name, "gate")
    # Signals with the same name help the proof. If one now means something else, a second try only compares registers and ports.
    proof = ("design -copy-from gold -as gold gold; design -copy-from gate -as gate gate; {hide}equiv_make gold gate equiv; "
             "hierarchy -top equiv; opt_clean; equiv_struct; equiv_simple -undef; equiv_induct -undef -seq 2; equiv_status -assert")
    hide = "cd gate; rename -hide w:* t:$dff %co1:+[Q] w:* %i %d; cd ..; "
    log = ""
    for h in ("", hide):
        try:
            code, log, out = _yosys(files, prepare + proof.format(hide=h), timeout)
        except synth.subprocess.TimeoutExpired:
            return "The proof ran out of time. Stay closer to the original structure."
        if "gate.json" not in out:
            err = re.findall(r"^(?:ERROR|.*?: ERROR|Warning: Wire .*undriven|found and reported).*", log, re.M)
            return "The module does not compile: " + ("\n".join(err)[-1200:] or log[-1200:])
        a, b = (json.loads(out[f"{d}.json"])["modules"][name]["ports"] for d in ("gold", "gate"))
        shape = [{n: (p["direction"], len(p["bits"])) for n, p in x.items()} for x in (a, b)]
        ia, ib = (_shape(json.loads(out[f"{d}_cells.json"])["modules"][name]["cells"]) for d in ("gold", "gate"))
        if ia[0] != ib[0]:
            return "The instances of other modules changed: " + ", ".join(sorted({n for n, _ in set(ia[0].items()) ^ set(ib[0].items())})[:6])
        if shape[0] != shape[1]:
            return "The ports changed: " + ", ".join(sorted({n for n, _ in set(shape[0].items()) ^ set(shape[1].items())})[:8])
        if ib[1] > ia[1]:
            return "Registers lost their asynchronous reset."
        if code == 0 and "Equivalence successfully proven" in log:
            return None
    names = sorted({m.replace("_gold", "") for m in re.findall(r"Unproven \$equiv \S+: \\(\S+)", log)})
    return ("The behavior is not proven to be the same. These registers or outputs differ, or could not be compared: "
            + (", ".join(names[:12]) or log[-500:]))


def watch_all(rtl):
    """Simulators do not watch signals that a function reads on its own when it is called under `always @*`, but synthesis does.
    `always_comb` watches them, so that the programs run on the same behavior that the proof and the chip have."""
    return re.sub(r"\balways\s*@\s*(\*|\(\s*\*\s*\))", "always_comb", rtl)


def screen(text, name, old):
    """(module source, None) or (None, reason)."""
    rtl = coder.extract(text, name)
    if not rtl:
        return None, "The answer has no complete module in a code block."
    code = harness.strip_comments(rtl)
    if len(re.findall(r"\bmodule\s+\w+", code)) != 1:
        return None, "The answer must define exactly one module."
    why = harness.screen(rtl)
    if why:
        return None, why
    if re.search(r"'\s*s?[bodh][0-9a-f_]*[xz?]|'[xz]\b|\bcase[xz]\b|\(\*(?!\))|\bassume\b|\bassert\b", code, re.I):
        return None, "x and z values, casex, casez, attributes and assertions are not allowed."
    rtl = watch_all(rtl)
    if "`default_nettype" not in rtl:
        rtl = "`default_nettype none\n" + rtl + "\n`default_nettype wire"
    if code.split() == harness.strip_comments(old).split():
        return None, "The module is unchanged."
    return rtl + "\n", None


def programs_pass(design, modules):
    """Names of the design's own programs that fail with these modules, on the simulated chip."""
    from .bench import chipbench
    with tempfile.TemporaryDirectory() as td:
        for n, t in modules.items():
            Path(td, f"{n}.sv").write_text(t)
        jobs = programs(design)
        res = chipbench.run(Path(td), sorted(jobs), which="visible", programs=jobs)
    return {n: r["reason"][:300] for n, r in res.items() if not r["passed"]}


def programs(design):
    """The visible programs only: hidden ones measure a design and must not steer it."""
    design = Path(design)
    if (design / "jobs.json").exists():
        return json.loads((design / "jobs.json").read_text())
    import importlib.util
    spec = importlib.util.spec_from_file_location("improver_asm", design / "asm.py")
    asm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(asm)
    return {f.stem: asm.assemble(f.read_text()) for f in sorted((design / "programs").glob("*.s"))}


# ---- the agent

class Improver:
    def __init__(self, name, backend=kaggle, root=ROOT / "runs"):
        self.name, self.backend, self.path = name, backend, root / name / "improver.json"
        self.s = json.loads(self.path.read_text()) if self.path.exists() else None

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.s, indent=1) + "\n")
        os.replace(tmp, self.path)

    def start(self, design, model="qwen4-35b", samples=12, rounds=3):
        if self.s:
            raise RuntimeError("run exists")
        modules = read(ROOT / design)
        base = chip(modules)
        if not base["ok"]:
            raise RuntimeError(base["log"])
        self.s = dict(design=str(design), model=model, samples=samples, rounds=rounds, round=0, job=None, jobs=[], base=base, now=base,
                      modules=modules, tried=[])
        self.save()

    def share(self):
        """Samples per module, by its size on the chip. Every module gets at least one."""
        code = harness.strip_comments("\n".join(self.s["modules"].values()))
        size = {n: len(harness.strip_comments(t)) * (1 + (len(re.findall(rf"\b{n}\b", code)) > 2)) for n, t in self.s["modules"].items()}
        out = dict.fromkeys(size, 1)
        for _ in range(self.s["samples"] - len(out)):
            n = max(size, key=lambda n: size[n] / out[n])
            out[n] += 1
        return out

    def prompt(self, name, aim):
        s, now, base = self.s, self.s["now"], self.s["base"]
        text = (f"Module `{name}` of a chip. The whole chip without its memories measures {now['area']} um^2, and its slowest path takes {now['delay']} ps "
                f"before layout (the original: {base['area']} um^2 and {base['delay']} ps).\n\n{anatomy(name, s['modules'])}\n\n")
        users = [n for n, t in s["modules"].items() if n != name and re.search(rf"\b{name}\b", harness.strip_comments(t))]
        for u in users:
            text += f"It is used in this module, for context only:\n```verilog\n{s['modules'][u].strip()}\n```\n\n"
        past = [t for t in s["tried"] if t["module"] == name]
        good = sorted((t for t in past if t.get("chip")), key=lambda t: cost(t["chip"], base))[:3]
        if good:
            text += "Earlier rewrites that were proven the same, and the chip with each:\n" + "\n".join(
                f"- {t['chip']['area']} um^2, {t['chip']['delay']} ps: {t['idea']}" for t in good) + "\n\n"
        bad = [t for t in past if not t.get("chip")][-4:]
        if bad:
            text += "Earlier rewrites that were thrown away:\n" + "\n".join(f"- {t['idea']} Reason: {t['why'][:300]}" for t in bad) + "\n\n"
        return (text + f"The module to rewrite:\n```verilog\n{s['modules'][name].strip()}\n```\n\n{aim} Describe your changes in at most three sentences. Then give "
                "the complete module.")

    def requests(self):
        aims = ["Make the chip smaller without making it slower.", "Shorten the slowest path without making the chip larger.",
                "Look for the single change that helps most, for area or for speed."]
        out, k = [], 0
        for name, n in self.share().items():
            for _ in range(n):
                out.append(kaggle.request(f"{name}/{len(out)}", [{"role": "system", "content": RULES},
                                                               {"role": "user", "content": self.prompt(name, aims[k % 3])}],
                                          temperature=1.0, max_tokens=TOKENS))
                k += 1
        return out

    def judge(self, name, text):
        s = self.s
        idea = " ".join(re.split(r"```", text)[0].split())[-600:]
        out = dict(module=name, round=s["round"], idea=idea)
        rtl, why = screen(text, name, s["modules"][name])
        why = why or same(s["modules"][name], rtl, name, "\n".join(t for n, t in s["modules"].items() if n != name))
        return dict(out, why=why) if why else dict(out, rtl=rtl, chip=chip({**s["modules"], name: rtl}))

    def combine(self, found):
        """Take the best rewrite, then each next one that still helps on top of it."""
        s = self.s
        for t in sorted((t for t in found if t.get("chip") and t["chip"]["ok"]), key=lambda t: cost(t["chip"], s["base"])):
            if any(u.get("used") for u in found if u is not t and u["module"] == t["module"]):
                continue                    # both start from the same version of this module
            if not better(t["chip"], s["now"], s["base"]) and not any(u.get("used") for u in found):
                break
            modules = {**s["modules"], t["module"]: t["rtl"]}
            m = chip(modules)
            if not better(m, s["now"], s["base"]):
                continue
            t["failed"] = programs_pass(ROOT / s["design"], modules)
            if not t["failed"]:
                t["used"], s["modules"], s["now"] = True, modules, m

    def step(self):
        s = self.s
        if s["job"]:
            d = self.backend.wait(s["job"]["ref"], s["job"]["id"], limit_s=12000)
            texts = [(k.split("/")[0], t) for k, ts in d["texts"].items() for t in ts]
            with ThreadPoolExecutor(WORKERS) as ex:
                found = list(ex.map(lambda x: self.judge(*x), texts))
            self.combine(found)
            s["tried"] += found
            s["jobs"].append(dict(id=s["job"]["id"], log=d["log"]))
            s["job"], s["round"] = None, s["round"] + 1
            self.save()
        if s["round"] >= s["rounds"]:
            return "finished: " + self.show()
        jid, m = f"{self.name}-r{s['round']}", model_test.MODELS[s["model"]]
        ref = self.backend.submit_gguf(jid, m["repo"], m["revision"], m["files"], self.requests(), m["template"], kernel=KERNEL,
                                       context=TOKENS + 14000, slots=3, seed=s.get("seed", 0) + s["round"], limit_s=9000, thinking=THINK)
        s["job"] = dict(id=jid, ref=ref)
        self.save()
        return f"submitted {jid}"

    def show(self):
        s, n = self.s, self.s["now"]
        proven = [t for t in s["tried"] if t.get("chip")]
        return (f"{len(s['tried'])} rewrites, {len(proven)} proven the same, {sum(bool(t.get('used')) for t in proven)} used. Area {s['base']['area']} -> "
                f"{n['area']} um^2, slowest path {s['base']['delay']} -> {n['delay']} ps before layout")

    def write(self, out):
        """The improved chip beside the original's programs, manual and layout settings."""
        out, design = Path(out), ROOT / self.s["design"]
        shutil.copytree(design, out, ignore=shutil.ignore_patterns("*.sv", "__pycache__"))
        for f in design.glob("*.sv"):
            (out / f.name).write_text(self.s["modules"][name_of(f.read_text())])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("action", choices=["start", "step", "show", "write"])
    ap.add_argument("path", nargs="?")
    ap.add_argument("--model", default="qwen4-35b", choices=model_test.MODELS)
    ap.add_argument("--samples", type=int, default=12)
    ap.add_argument("--rounds", type=int, default=3)
    a = ap.parse_args()
    imp = Improver(a.run)
    if a.action != "start" and not imp.s:
        ap.error(f"there is no run named {a.run}")
    if a.action in ("start", "write") and not a.path:
        ap.error(f"{a.action} needs the directory of a design")
    if a.action == "start":
        imp.start(a.path, a.model, a.samples, a.rounds)
    if a.action == "write":
        imp.write(a.path)
    print(imp.show() if a.action in ("show", "write") else imp.step())


if __name__ == "__main__":
    main()
