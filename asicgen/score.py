"""Scores for one RTL candidate. No model has any say in these numbers."""
from dataclasses import dataclass

from . import harness, synth


@dataclass
class Score:
    lint: bool
    synth: bool
    correctness: float
    area_um2: float
    delay_ps: float
    reward: float
    feedback: str
    match: float = 0.0  # mean share of right output samples, which ranks designs that fail the same tests


def reward(lint, synth_ok, p, area, budget):
    """Scalar training reward in [0, 1]. Search uses pareto_front instead."""
    if not lint:
        return 0.0
    if not synth_ok:
        return 0.1
    r = 0.2 + 0.5 * p
    if p == 1:
        r += 0.3 * min(1.0, max(0.0, 2 - area / budget))
    return r


def tool_notes(sim):
    """What a coder is told about a simulation."""
    failed = sorted((s for s in sim.scenarios if not s.passed), key=lambda s: s.cycle)
    out = [f"{len(failed)} of {len(sim.scenarios)} test scenarios fail."] if failed else []
    out += [f"{s.name}: cycle {s.cycle}, {s.signal or 'simulation'} expected {s.expected} got {s.actual}"
              for s in failed[:6]]
    if failed and failed[0].trace:
        out.append(f"Cycles before the first failure in {failed[0].name}:\n{failed[0].trace}")
        if failed[0].history:
            out.append(f"Wrong outputs over all cycles of {failed[0].name}, as value and number of cycles:\n"
                         + failed[0].history)
    return out


def score(rtl, contract, model_cls, scenarios):
    sim = harness.simulate(rtl, contract, model_cls, scenarios)
    if not sim.compiled:
        return Score(False, False, 0.0, 0.0, 0.0, 0.0, sim.log)
    syn = synth.synthesize(rtl, contract.name, contract.clock_ns)
    p = sim.pass_fraction
    notes = tool_notes(sim)
    if not syn.ok:
        errors = [x for x in syn.log.splitlines() if "ERROR" in x or "Warning" in x]
        notes.append("synthesis failed: " + ("\n".join(errors[-6:]) or syn.log)[-1500:])
    return Score(True, syn.ok, p, syn.area_um2, syn.delay_ps,
                 reward(True, syn.ok, p, syn.area_um2, contract.area_budget_um2), "\n".join(notes),
                 sum(s.match for s in sim.scenarios) / max(1, len(sim.scenarios)))


def gate(t, total, theta_min=0.5, alpha=1.0):
    """Minimum correctness to stay in the pool at round t of total."""
    return theta_min + (1 - theta_min) * (t / total) ** alpha


def pareto_front(scores):
    """Indices not dominated on (correctness, area, delay). Only synthesizable designs."""
    def key(s):
        return (-s.correctness, s.area_um2, s.delay_ps)
    ok = [i for i, s in enumerate(scores) if s.synth]
    return [i for i in ok if not any(
        all(a <= b for a, b in zip(key(scores[j]), key(scores[i]))) and key(scores[j]) != key(scores[i])
        for j in ok)]
