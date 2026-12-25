"""Searches added instructions for the generated processor, on the training protocols only.

    python -m asicgen.gen.search OUT_DIR [--max N] [--table START.json]

Greedy: in each round, the pattern that saves the most program words per area on the real compiler is added. A pattern
counts only by what it saves in protocol families, and one that helps a single family is refused, since the hidden
protocols are not of a known family. The tables of all rounds are then measured on the generated chip.
"""
import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .. import isa
from ..bench import chipbench
from ..tio import mine
from ..tio.corpus import PROGRAMS
from . import compiler, measure, table

FAMILIES_MIN = 2


def words(d):
    """{program: words}, with a full memory for a program that does not compile."""
    t, out = table.Table(d), {}
    kinds = chipbench.tasks_of("visible")
    for n, p in PROGRAMS.items():
        try:
            out[n] = compiler.compile(t, [p["prog"]], kinds[n]["pins"])["words"]
        except compiler.CompileError:
            out[n] = compiler.BANK
    return out


def pattern_text(pat):
    """A mined pattern in the form that a design table uses, or None if it cannot be written that way."""
    text = mine.show(pat)
    try:
        return text if mine.canonical(isa.parse_pattern(text)) == mine.canonical(pat) else None
    except (isa.SpecError, ValueError):
        return None


def with_extra(d, texts):
    return dict(d, instructions=[*d.get("instructions", []), *({"name": f"x{i}", "semantics": t} for i, t in enumerate(texts))])


def trial(job):
    d, texts = job
    try:
        return words(with_extra(d, texts))
    except isa.SpecError:
        return None


def search(d, limit, log=print, workers=3):
    area, base = mine.AreaModel(), words(d)
    pats = [p for p in mine.candidates(mine.load()) if p != mine.FAST_LOOPS]
    area.prepare(pats)
    cands = {t: area(p) for p in pats if (t := pattern_text(p))}
    log(f"{len(cands)} candidates of {len(pats)} patterns, {sum(base.values())} words at the start")
    chosen, now, rounds = [], base, []
    with ProcessPoolExecutor(workers) as ex:
        while len(chosen) < limit:
            todo = [t for t in cands if t not in chosen]
            best = None
            for t, w in zip(todo, ex.map(trial, [(d, [*chosen, t]) for t in todo], chunksize=8)):
                if w is None:
                    cands.pop(t)
                    continue
                saved = {n: now[n] - w[n] for n in w}
                fams = {PROGRAMS[n]["family"] for n, x in saved.items() if x > 0}
                # Gains count by family with a limit each, so one long program cannot decide.
                gain = sum(min(6, sum(max(0, x) for n, x in saved.items() if PROGRAMS[n]["family"] == f)) for f in fams)
                if len(fams) >= FAMILIES_MIN and sum(saved.values()) > 0:
                    key = (gain / (200 + cands[t]), t, w)
                    best = max(best or key, key, key=lambda k: k[0])
            if not best:
                break
            chosen.append(best[1])
            now = best[2]
            rounds.append(dict(added=best[1], area_um2=round(cands[best[1]]), words=sum(now.values())))
            log(len(chosen), rounds[-1], flush=True)
    return chosen, rounds


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--max", type=int, default=12)
    ap.add_argument("--table")
    a = ap.parse_args()
    start = json.loads(Path(a.table).read_text()) if a.table else {}
    chosen, rounds = search(start, a.max)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for n in sorted({2, 4, 6, 8, 10, len(chosen)}):
        if n <= len(chosen):
            d = with_extra(start, chosen[:n])
            m = measure.measure(d, workers=3)
            m.pop("log")
            (out / f"search{n}.json").write_text(json.dumps(d, indent=1) + "\n")
            rounds[n - 1]["measured"] = m
            print(n, {k: m[k] for k in ("passed", "failed", "total_words", "lane_um2", "logic_ps")}, flush=True)
            (out / "search.json").write_text(json.dumps(rounds, indent=1) + "\n")
