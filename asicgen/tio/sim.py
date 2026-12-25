"""Event simulator for timed-I/O programs and Python checkers sharing wires.

An agent is a generator that yields ("until", t) or ("wait", pin, level) and drives pins
through World.drive. Two agents driving a pin to opposite levels is an error.
"""
from .lang import MASK, OPS


class ProtocolError(Exception):
    pass


class World:
    def __init__(self, pull=None):
        self.now = 0
        self.pull = pull or {}  # idle level of undriven pins, default 1
        self.drivers = {}

    def drive(self, agent, pin, level):
        """level None releases the pin."""
        self.drivers.setdefault(pin, {})[agent] = level
        self.level(pin)

    def level(self, pin):
        vals = {v for v in self.drivers.get(pin, {}).values() if v is not None}
        if len(vals) > 1:
            raise ProtocolError(f"contention on {pin} at {self.now}")
        return vals.pop() if vals else self.pull.get(pin, 1)

    def run(self, agents, limit):
        state = {a: ("until", 0) for a in agents}
        while state:
            progress = True
            spins = 0
            while progress:
                progress = False
                spins += 1
                if spins > 10000:
                    raise ProtocolError(f"no time passes at {self.now}")
                for a in list(state):
                    w = state[a]
                    if w[0] == "until" and w[1] <= self.now or w[0] == "wait" and self.level(w[1]) == w[2]:
                        progress = True
                        try:
                            state[a] = next(agents[a])
                        except StopIteration:
                            del state[a]
            times = [w[1] for w in state.values() if w[0] == "until"]
            if not times or min(times) > limit:
                return
            self.now = min(times)


def program(world, name, prog, host_in, host_out, trace):
    """Run a program. trace collects statement paths, and ("t", clocks) at each deadline."""
    regs, fifo = {}, list(host_in)
    clock = [0]  # current deadline

    def ev(e):
        if e[0] == "k":
            return e[1]
        if e[0] == "r":
            return regs[e[1]]
        if e[0] == "in":
            return world.level(e[1][1])
        return OPS[e[0]](ev(e[1]), ev(e[2])) & MASK

    class End(Exception):
        pass

    def run(s, path):
        op = s[0]
        if op == "seq":
            for i, x in enumerate(s[1:], 1):
                yield from run(x, path + (i,))
            return
        trace.append(path)
        if op == "set":
            world.drive(name, s[1][1], ev(s[2]) & 1)
        elif op == "oe":
            world.drive(name, s[1][1], 0 if ev(s[2]) & 1 else None)
        elif op == "let":
            regs[s[1][1]] = ev(s[2])
        elif op == "adv":
            n = ev(s[1])
            clock[0] += n
            trace.append(("t", n))
            yield ("until", clock[0])
        elif op == "wait":
            if world.level(s[1][1]) != s[2][1]:
                yield ("wait", s[1][1], s[2][1])
                trace.append(("t", world.now - clock[0]))
                clock[0] = world.now
        elif op == "pull":
            if not fifo:
                raise End
            regs[s[1][1]] = fifo.pop(0)
        elif op == "push":
            host_out.append(ev(s[1]))
        elif op == "repeat":
            for _ in range(ev(s[1])):
                yield from run(s[2], path + (2,))
                trace.append(path + ("next",))
        elif op == "if":
            yield from run(s[2] if ev(s[1]) else s[3], path + (2 if ev(s[1]) else 3,))
        elif op == "loop":
            while True:
                yield from run(s[1], path + (1,))
                trace.append(path + ("next",))
        else:
            raise ValueError(op)

    try:
        yield from run(prog, ())
    except End:
        pass
