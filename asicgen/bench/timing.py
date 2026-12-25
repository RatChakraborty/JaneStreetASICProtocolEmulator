"""Small tasks that measure a design's pin timing in clocks, to check the statements in its manual."""
from ..tio.sim import ProtocolError
from ..tio.corpus import until

TASKS = {}


def latency(want):
    """Y must fall exactly this long after X."""
    def check(w):
        yield until(w, 700)
        for gap in (0, 1, 2):
            w.drive("peer", "X", 0)
            t = w.now
            yield ("wait", "Y", 0)
            if w.now - t != want:
                raise ProtocolError(f"Y fell {w.now - t} clocks after X")
            yield until(w, 400 + gap)
            w.drive("peer", "X", 1)
            yield until(w, 400)
    return check


def sample(at):
    """X falls, and is 1 again only during the one clock that starts this long after that."""
    def check(w):
        yield until(w, 700)
        w.drive("peer", "X", 0)
        yield until(w, at)
        w.drive("peer", "X", 1)
        yield until(w, 1)
        w.drive("peer", "X", 0)
        yield until(w, 700)
        w.drive("peer", "X", 1)
        yield until(w, 700)
    return check


for n in range(1, 130):
    TASKS[f"latency{n}"] = dict(pins={"X": "in", "Y": "out"}, host_in=[], expect=[], limit=9000, check=latency(n))
    TASKS[f"sample{n}"] = dict(pins={"X": "in"}, host_in=[], expect=[1], limit=9000, check=sample(n))
