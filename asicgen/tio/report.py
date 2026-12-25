"""Mine the corpus, then hold out each protocol family. Usage: python -m asicgen.tio.report"""
import json
from concurrent.futures import ProcessPoolExecutor

from ..contract import ROOT
from . import mine


def summary(rows):
    return dict(words=sum(r["words"] for r in rows.values()),
                on_time=sum(r["late"] == 0 for r in rows.values()), programs=len(rows))


def fold(fam):
    """Instructions mined without one family, applied to that family."""
    progs = mine.load()
    isa = mine.mine([p for p in progs if p.family != fam], mine.AreaModel())
    rows = mine.evaluate([p for p in progs if p.family == fam], isa)
    return {n: dict(family=fam, words=r["words"], late=r["late"], extra_instructions=len(isa))
            for n, r in rows.items()}


def main():
    progs, area = mine.load(), mine.AreaModel()
    chosen = mine.mine(progs, area, log=print)
    base, full = mine.evaluate(progs, []), mine.evaluate(progs, chosen)
    out = {
        "instructions": [dict(pattern=mine.show(c), area_um2=round(area(c)),
                              programs=[p.name for p in progs if c == mine.FAST_LOOPS or full[p.name]["uses"][c]]) for c in chosen],
        "all": dict(base=summary(base), mined=summary(full), area_um2=round(sum(map(area, chosen)))),
        "programs": {n: dict(base_words=base[n]["words"], base_late=base[n]["late"],
                             words=full[n]["words"], late=full[n]["late"]) for n in full},
        "held_out": {},
    }
    families = list(dict.fromkeys(p.family for p in progs))
    # Fill the area cache once: concurrent folds would otherwise redo and overwrite it.
    area.prepare([c for f in families for c in mine.candidates([p for p in progs if p.family != f])])
    with ProcessPoolExecutor(4) as ex:
        for rows in ex.map(fold, families):
            out["held_out"].update(rows)
    path = ROOT / "results" / "isa_mining.json"
    path.write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out["all"]))
    print(f"{'program':15} {'base':>9} {'mined':>9} {'held out':>9}   words/clocks late")
    for n, r in out["programs"].items():
        h = out["held_out"][n]
        print(f"{n:15} {r['base_words']:5}/{r['base_late']:<3} {r['words']:5}/{r['late']:<3} {h['words']:5}/{h['late']:<3}")


if __name__ == "__main__":
    main()
