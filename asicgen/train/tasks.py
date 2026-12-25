"""Practice modules: small clocked designs drawn from parameterized families, each with a Python model that checks answers.

    python -m asicgen.train.tasks [FAMILY]      prints one task of each family

They train the skills that the evaluation needs (counting clocks, handshakes, shifting, edge cases) on other modules. No
family builds one of the evaluation's modules or a hidden protocol. Each family also has a correct design, which only proves
in the tests that the text and the model agree. It is never given to a model or used for training.
"""
import random
import sys
from dataclasses import dataclass

from ..contract import Contract, Port

HELD_OUT = ("burst_shifter", "pulse_meter", "stack", "sequencer")  # these families are only for tests


@dataclass(frozen=True)
class Task:
    id: str
    family: str
    contract: Contract
    model: type
    scenarios: dict
    reference: str


class Base:
    """Outputs depend on registers only and are unknown before and during reset."""

    def __init__(self):
        self.s = None

    def outputs(self, i):
        names = [p.name for p in self.contract.outputs]
        if self.s is None or not i["rst_n"]:
            return dict.fromkeys(names)
        return dict(zip(names, self.out(self.s)))

    def step(self, i):
        if not i["rst_n"]:
            self.s = self.reset()
        elif self.s is not None:
            self.s = self.next(dict(self.s), i)


FAMILIES = {}


def family(f):
    FAMILIES[f.__name__] = f
    return f


RESET = "rst_n is an active-low synchronous or asynchronous reset. "


def make(name, ins, outs, text, reset, nxt, out, body, bias=None):
    return dict(name=name, ports=[("clk", "input", 1), ("rst_n", "input", 1), *((n, "input", w) for n, w in ins),
                                  *((n, "output", w) for n, w in outs)],
                text=RESET + text, reset=reset, next=nxt, out=out, body=body, bias=bias or {})


@family
def pulse_train(r):
    n, inv, retrig = r.choice((3, 4, 5)), r.choice((0, 1)), r.choice((0, 1))
    on = 1 - inv

    def nxt(s, i):
        if i["go"] and (retrig or not s["left"]):
            return dict(left=i["count"], high=i["width"], w=i["width"], ph=1)
        if s["left"]:
            if s["high"]:
                s["high"] -= 1
            else:
                s["high"] = s["w"]
                s["ph"] ^= 1
                s["left"] -= s["ph"]
        return s
    text = (f"Pulse generator. When idle, pulse is {inv} and active is 0. If go is 1 at a rising clock edge while idle, count and "
            f"width are captured, and from the next cycle the module sends count pulses. Each pulse is {on} for width+1 cycles and "
            f"then {inv} for width+1 cycles. active is 1 from the first cycle of the first pulse to the last cycle of the {inv} part of "
            "the last pulse. With count 0 nothing is sent and active stays 0. "
            + ("If go is 1 while active is 1, the running train is dropped and a new one starts in the next cycle with the count "
               "and width of that edge; with count 0 this ends the train." if retrig else "go is ignored while active is 1."))
    return make("pulse_train", [("go", 1), ("count", n), ("width", 3)], [("pulse", 1), ("active", 1)], text,
                lambda: dict(left=0, high=0, w=0, ph=0), nxt,
                lambda s: (on if s["left"] and s["ph"] else inv, int(s["left"] > 0)), f"""
  logic [{n-1}:0] left; logic [2:0] c, w; logic ph;
  assign active = left != 0; assign pulse = (active && ph) ^ 1'b{inv};
  always_ff @(posedge clk) if (!rst_n) begin left <= 0; c <= 0; w <= 0; ph <= 0; end
    else if (go && ({retrig} || !active)) begin left <= count; c <= width; w <= width; ph <= 1; end
    else if (active) begin
      if (c != 0) c <= c - 1;
      else begin c <= w; ph <= !ph; if (!ph) left <= left - 1; end
    end""", dict(go=0.03 if retrig else 0.3))


@family
def burst_shifter(r):
    w, msb, idle, div = r.choice((5, 6, 12)), r.choice((0, 1)), r.choice((0, 1)), r.choice((2, 3, 5))

    def nxt(s, i):
        if s["n"]:
            s["c"] += 1
            if s["c"] == div:
                s["c"], s["n"] = 0, s["n"] - 1
                s["d"] = (s["d"] << 1) % (1 << w) if msb else s["d"] >> 1
        elif i["load"]:
            s = dict(n=w, c=0, d=i["word"])
        return s
    text = (f"Shift-out engine. When idle, sdo is {idle}, strobe is 0 and ready is 1. If load is 1 at a rising clock edge while ready "
            f"is 1, word is captured, ready is 0 from the next cycle, and sdo carries the {w} bits of word, "
            f"{'most' if msb else 'least'} significant first, starting in that next cycle. Each bit lasts {div} cycles. strobe is 1 only in "
            "the last cycle of each bit. ready returns to 1 in the cycle after the last cycle of the last bit, and a load is accepted "
            "in that cycle. load is ignored while ready is 0.")
    return make("burst_shifter", [("load", 1), ("word", w)], [("sdo", 1), ("strobe", 1), ("ready", 1)], text,
                lambda: dict(n=0, c=0, d=0), nxt,
                lambda s: ((s["d"] >> (w - 1) if msb else s["d"] & 1) if s["n"] else idle, int(s["n"] > 0 and s["c"] == div - 1),
                           int(not s["n"])), f"""
  logic [{w-1}:0] d; logic [3:0] n; logic [2:0] c;
  assign ready = n == 0; assign strobe = !ready && c == {div-1}; assign sdo = ready ? 1'b{idle} : d[{w-1 if msb else 0}];
  always_ff @(posedge clk) if (!rst_n) begin d <= 0; n <= 0; c <= 0; end
    else if (ready) begin if (load) begin d <= word; n <= {w}; c <= 0; end end
    else if (c == {div-1}) begin c <= 0; n <= n - 1; d <= {'d << 1' if msb else 'd >> 1'}; end
    else c <= c + 1;""", dict(load=0.2))


@family
def sampler(r):
    w, first, gap, msb = r.choice((4, 6, 7)), r.choice((1, 2, 4)), r.choice((1, 2, 3)), r.choice((0, 1))

    def nxt(s, i):
        s["v"] = 0
        if s["n"]:
            s["c"] -= 1
            if not s["c"]:
                s["d"] = (s["d"] << 1 | i["line"]) % (1 << w) if msb else s["d"] >> 1 | i["line"] << (w - 1)
                s["n"], s["c"] = s["n"] - 1, gap
                if not s["n"]:
                    s["v"], s["q"] = 1, s["d"]
        elif i["trig"]:
            s["n"], s["c"] = w, first
        return s
    text = (f"Timed sampler. When a rising clock edge sees trig at 1 while busy is 0, call it edge 0. busy is 1 from the next cycle. The "
            f"module samples line at edge {first} and then every {gap} edge{'s' if gap > 1 else ''}, {w} samples in all. "
            f"The first sample is the {'most' if msb else 'least'} significant bit of the result. In the cycle after the edge of the last "
            "sample, busy is 0, valid is 1 for one cycle, and result holds the new value. result keeps it until the next result "
            "is complete and is 0 after reset. trig is ignored while busy is 1, and is accepted in the cycle where valid is 1.")
    return make("sampler", [("trig", 1), ("line", 1)], [("busy", 1), ("valid", 1), ("result", w)], text,
                lambda: dict(n=0, c=0, d=0, q=0, v=0), nxt, lambda s: (int(s["n"] > 0), s["v"], s["q"]), f"""
  logic [{w-1}:0] d; logic [2:0] n, c; wire [{w-1}:0] e = {f'{{d[{w-2}:0], line}}' if msb else f'{{line, d[{w-1}:1]}}'};
  assign busy = n != 0;
  always_ff @(posedge clk) if (!rst_n) begin d <= 0; n <= 0; c <= 0; valid <= 0; result <= 0; end
    else begin valid <= 0;
      if (busy) begin
        if (c == 1) begin d <= e; n <= n - 1; c <= {gap}; if (n == 1) begin valid <= 1; result <= e; end end
        else c <= c - 1;
      end else if (trig) begin n <= {w}; c <= {first}; end
    end""", dict(trig=0.2))


@family
def tick_generator(r):
    w, tog = r.choice((3, 4, 5)), r.choice((0, 1))

    def nxt(s, i):
        s["t"] = 0
        if i["sync"]:
            s["c"] = 0
        elif i["en"]:
            if s["c"] >= i["period"]:
                s["c"], s["t"], s["g"] = 0, 1, s["g"] ^ 1
            else:
                s["c"] += 1
        return s
    outs = [("tick", 1), ("phase", w)] + ([("half", 1)] if tog else [])
    text = (f"Tick generator with a {w}-bit counter, which is shown on phase and is 0 after reset. At a rising clock edge: if sync is 1, "
            "the counter becomes 0. Otherwise, if en is 1, the counter becomes 0 when it is greater than or equal to period, and "
            "goes up by 1 when it is less. Otherwise it keeps its value. tick is a register: it is 1 in a cycle exactly when the "
            "edge before that cycle returned the counter to 0 because of period, not because of sync. "
            + ("half is a register that is 0 after reset and inverts at each edge that sets tick." if tog else ""))
    return make("tick_generator", [("en", 1), ("sync", 1), ("period", w)], outs, text.strip(),
                lambda: dict(c=0, t=0, g=0), nxt, lambda s: (s["t"], s["c"], s["g"])[:len(outs)], f"""
  {'' if tog else 'logic half;'}
  always_ff @(posedge clk) if (!rst_n) begin phase <= 0; tick <= 0; half <= 0; end
    else begin tick <= 0;
      if (sync) phase <= 0;
      else if (en) begin if (phase >= period) begin phase <= 0; tick <= 1; half <= !half; end else phase <= phase + 1; end
    end""", dict(en=0.8, sync=0.05, period="hold"))


@family
def glitch_filter(r):
    n, init, edges = r.choice((2, 3, 5)), r.choice((0, 1)), r.choice((0, 1))

    def nxt(s, i):
        s["e"] = 0
        if i["raw"] == s["q"]:
            s["c"] = 0
        elif s["c"] == n - 1:
            s.update(q=i["raw"], c=0, e=1)
        else:
            s["c"] += 1
        return s
    outs = [("clean", 1)] + ([("changed", 1)] if edges else [])
    text = (f"Glitch filter. clean is a register that is {init} after reset. It takes a new level only after raw has differed from clean at {n} "
            f"rising clock edges in a row: clean changes at the {n}{'nd' if n == 2 else 'rd' if n == 3 else 'th'} of these edges, so the new level "
            "is visible in the next cycle. An edge where raw equals clean starts the count again from zero. "
            + ("changed is 1 for one cycle, the first cycle in which clean shows a new level." if edges else ""))
    return make("glitch_filter", [("raw", 1)], outs, text.strip(), lambda: dict(q=init, c=0, e=0), nxt,
                lambda s: (s["q"], s["e"])[:len(outs)], f"""
  logic [2:0] c; {'' if edges else 'logic changed;'}
  always_ff @(posedge clk) if (!rst_n) begin clean <= {init}; c <= 0; changed <= 0; end
    else begin changed <= 0;
      if (raw == clean) c <= 0;
      else if (c == {n-1}) begin clean <= raw; c <= 0; changed <= 1; end
      else c <= c + 1;
    end""", dict(raw="hold"))


@family
def watchdog(r):
    w, sticky = r.choice((2, 3, 4, 5)), r.choice((0, 1))

    def nxt(s, i):
        if i["kick"]:
            return dict(c=i["limit"], run=1, x=0)
        if s["run"]:
            if s["c"]:
                s["c"] -= 1
            else:
                s.update(run=0, x=1)
        elif not sticky:
            s["x"] = 0
        return s
    text = ("Watchdog timer. After reset it is stopped: running is 0 and expired is 0. If kick is 1 at a rising clock edge, limit is "
            "captured, and from the next cycle running is 1 and expired is 0; this also restarts a running timer. If no other kick "
            "comes, running stays 1 for limit+1 cycles. In the cycle after them, running is 0 and expired is 1. "
            + ("expired then stays 1 until the next kick or reset. " if sticky else "expired is 1 for only one cycle. ")
            + "A kick at the edge that would end the last running cycle restarts the timer, so it does not expire.")
    return make("watchdog", [("kick", 1), ("limit", w)], [("running", 1), ("expired", 1)], text, lambda: dict(c=0, run=0, x=0), nxt,
                lambda s: (s["run"], s["x"]), f"""
  logic [{w-1}:0] c;
  always_ff @(posedge clk) if (!rst_n) begin c <= 0; running <= 0; expired <= 0; end
    else if (kick) begin c <= limit; running <= 1; expired <= 0; end
    else if (running) begin if (c != 0) c <= c - 1; else begin running <= 0; expired <= 1; end end
    else if (!{sticky}) expired <= 0;""", dict(kick=0.12))


@family
def pwm(r):
    w, top = r.choice(((3, 7), (4, 15), (4, 9), (3, 5)))

    def nxt(s, i):
        if i["set"]:
            s["next"] = i["duty"]
        if s["c"] == top:
            s["c"], s["d"] = 0, i["duty"] if i["set"] else s["next"]
        else:
            s["c"] += 1
        return s
    text = (f"PWM output with a buffered duty value. A counter starts at 0 after reset, goes up by 1 at every rising clock edge and "
            f"returns to 0 after {top}. pwm is 1 in the cycles where the counter is less than the duty value in use. If set is 1 at an edge, duty is "
            f"stored in a buffer. The value in use only changes at the edge where the counter returns to 0: it then takes the buffer, or "
            "duty itself if set is 1 at that same edge. The buffer and the value in use are 0 after reset. first is 1 in the cycles "
            "where the counter is 0.")
    return make("pwm_buffered", [("set", 1), ("duty", w)], [("pwm", 1), ("first", 1)], text, lambda: dict(c=0, d=0, next=0), nxt,
                lambda s: (int(s["c"] < s["d"]), int(s["c"] == 0)), f"""
  logic [{w-1}:0] c, d, b; assign pwm = c < d; assign first = c == 0;
  always_ff @(posedge clk) if (!rst_n) begin c <= 0; d <= 0; b <= 0; end
    else begin if (set) b <= duty;
      if (c == {top}) begin c <= 0; d <= set ? duty : b; end else c <= c + 1; end""", dict(set=0.1))


@family
def edge_counter(r):
    w, kind, sat = r.choice((3, 4)), r.choice(("rising", "falling", "any")), r.choice((0, 1))
    m = (1 << w) - 1

    def nxt(s, i):
        a, b = s["p"], i["sig"]
        hit = {"rising": b and not a, "falling": a and not b, "any": a != b}[kind]
        s["p"] = b
        if i["snap"]:
            s["q"], s["n"] = s["n"], int(hit)
        elif hit:
            s["n"] = min(m, s["n"] + 1) if sat else (s["n"] + 1) & m
        return s
    text = (f"Edge counter. The module compares sig at each rising clock edge with sig at the clock edge before, which counts as 0 for the first edge "
            f"after reset. {'A change in either direction' if kind == 'any' else 'A change from 0 to 1' if kind == 'rising' else 'A change from 1 to 0'} "
            f"is an event. count is a {w}-bit register, 0 after reset, that goes up by 1 for an event and "
            f"{'stays at ' + str(m) + ' once it gets there' if sat else 'wraps from ' + str(m) + ' to 0'}. If snap is 1 at an edge, held takes the value that count has before "
            "this edge, and count becomes 1 if there is an event at this edge and 0 if not. held is 0 after reset and otherwise keeps its value.")
    hit = {"rising": "sig && !p", "falling": "!sig && p", "any": "sig != p"}[kind]
    return make("edge_counter", [("sig", 1), ("snap", 1)], [("count", w), ("held", w)], text, lambda: dict(p=0, n=0, q=0), nxt,
                lambda s: (s["n"], s["q"]), f"""
  logic p; wire hit = {hit};
  always_ff @(posedge clk) if (!rst_n) begin p <= 0; count <= 0; held <= 0; end
    else begin p <= sig;
      if (snap) begin held <= count; count <= hit; end
      else if (hit && !({sat} && &count)) count <= count + 1; end""", dict(snap=0.04))


@family
def pulse_meter(r):
    w, level = r.choice((3, 4)), r.choice((0, 1))
    m = (1 << w) - 1

    def nxt(s, i):
        s["v"] = 0
        if i["sig"] == level:
            s["n"] = min(m, s["n"] + 1)
        elif s["n"]:
            s.update(q=s["n"], v=1, o=int(s["n"] == m), n=0)
        return s
    text = (f"Pulse length meter. The module counts at how many rising clock edges in a row sig is {level}. The count stops at {m} for longer pulses. "
            f"At the first edge where sig is {1-level} after such a pulse, length takes the count, done is 1 for the one cycle after that "
            f"edge, and long is set to 1 if the count reached {m} and to 0 if not. length and long keep their values until the next "
            "pulse ends. All outputs are 0 after reset, and a pulse that is already there when reset ends is counted from the first "
            "edge without reset.")
    return make("pulse_meter", [("sig", 1)], [("length", w), ("done", 1), ("long", 1)], text, lambda: dict(n=0, q=0, v=0, o=0), nxt,
                lambda s: (s["q"], s["v"], s["o"]), f"""
  logic [{w-1}:0] n;
  always_ff @(posedge clk) if (!rst_n) begin n <= 0; length <= 0; done <= 0; long <= 0; end
    else begin done <= 0;
      if (sig == {level}) begin if (n != {m}) n <= n + 1; end
      else if (n != 0) begin length <= n; done <= 1; long <= n == {m}; n <= 0; end end""", dict(sig="hold"))


@family
def arbiter(r):
    n, hold = r.choice((2, 3, 4)), r.choice((0, 1))

    def nxt(s, i):
        if hold and s["g"] and s["g"] & i["req"]:
            return s
        for k in range(1, n + 1):
            j = (s["last"] + k) % n
            if i["req"] >> j & 1:
                return dict(g=1 << j, last=j)
        return dict(g=0, last=s["last"])
    text = (f"Round-robin arbiter for {n} requesters. grant is a register with at most one bit at 1, and is 0 after reset. At every rising clock edge "
            + ("the current grant stays if its requester still has its req bit at 1. Otherwise " if hold else "")
            + f"a new grant is chosen from the req bits at that edge. The search starts at the requester after the one granted "
            f"last, goes up in number and returns from {n-1} to 0, so the one granted last comes last. The first requester found with "
            f"req at 1 gets the grant. If req is 0, grant becomes 0 and the one granted last is remembered. After reset the "
            f"search starts at requester 0. busy is 1 exactly when grant is not 0.")
    cases = " ".join(f"{j}: " + " ".join(f"{'else ' if k > 1 else ''}if (req[{(j+k)%n}]) begin grant <= {1 << (j+k)%n}; last <= {(j+k)%n}; end"
                                       for k in range(1, n + 1)) + " else grant <= 0;" for j in range(n))
    return make("arbiter", [("req", n)], [("grant", n), ("busy", 1)], text, lambda: dict(g=0, last=n - 1), nxt,
                lambda s: (s["g"], int(s["g"] > 0)), f"""
  logic [1:0] last; assign busy = |grant;
  always_ff @(posedge clk) if (!rst_n) begin grant <= 0; last <= {n-1}; end
    else if (!({hold} && |(grant & req))) case (last) {cases} default: grant <= 0; endcase""", dict(req="hold"))


@family
def stack(r):
    w, n = r.choice(((4, 4), (8, 4), (4, 8), (6, 2)))

    def nxt(s, i):
        q = list(s["q"])
        if i["push"] and i["pop"] and q:
            q[-1] = i["din"]
        elif i["push"] and len(q) < n:
            q.append(i["din"])
        elif i["pop"] and not i["push"] and q:
            q.pop()
        return dict(q=q)
    a, b = n.bit_length(), (n - 1).bit_length()
    text = (f"Stack (last in, first out) for {n} values of {w} bits. Reset empties it. count shows the number of stored values. While count is not 0, "
            "top shows the newest value with no delay; while count is 0, top is unspecified. At a rising clock edge: if push is 1 "
            "and pop is 0, din is stored on top, or ignored if the stack is full. If pop is 1 and push is 0, the newest value is "
            "removed, or nothing happens if the stack is empty. If both are 1, din replaces the newest value and count stays the "
            "same, except that on an empty stack this acts as a push alone.")
    return make("stack", [("push", 1), ("pop", 1), ("din", w)], [("top", w), ("count", a)], text, lambda: dict(q=[]), nxt,
                lambda s: (s["q"][-1] if s["q"] else None, len(s["q"])), f"""
  logic [{w-1}:0] m [0:{n-1}]; wire [{b-1}:0] t = count[{b-1}:0] - 1'b1; assign top = m[t];
  always_ff @(posedge clk) if (!rst_n) count <= 0;
    else if (push && pop && count != 0) m[t] <= din;
    else if (push && count != {n}) begin m[count[{b-1}:0]] <= din; count <= count + 1; end
    else if (pop && !push && count != 0) count <= count - 1;""", dict(push=0.5, pop=0.4))


@family
def pattern_detector(r):
    n = r.choice((3, 4, 5))
    pat, overlap = r.randrange(1, (1 << n) - 1), r.choice((0, 1))

    def nxt(s, i):
        s["m"] = 0
        if i["valid"]:
            h = (s["h"] + (i["bit_in"],))[-n:]
            if len(h) == n and int("".join(map(str, h)), 2) == pat:
                s["m"], s["k"] = 1, (s["k"] + 1) & 15
                h = h if overlap else ()
            s["h"] = h
        return s
    text = (f"Serial pattern detector. At each rising clock edge where valid is 1, bit_in is the next bit of a stream. Edges with valid at 0 do not "
            f"change the stream. When the last {n} bits, oldest first, are {pat:0{n}b}, match is 1 for the one cycle after the edge of the "
            f"last bit, and hits, a 4-bit register that is 0 after reset, goes up by 1 at that edge and wraps from 15 to 0. "
            + ("Matches may overlap: bits of one match can also be part of the next." if overlap
               else f"Matches do not overlap: after a match, the next one needs {n} new bits.")
            + f" After reset, {n} new bits are needed as well.")
    return make("pattern_detector", [("valid", 1), ("bit_in", 1)], [("match", 1), ("hits", 4)], text,
                lambda: dict(h=(), m=0, k=0), nxt, lambda s: (s["m"], s["k"]), f"""
  logic [{n-1}:0] h; logic [2:0] c; wire [{n-1}:0] e = {{h[{n-2}:0], bit_in}};
  wire hit = valid && c >= {n-1} && e == {n}'d{pat};
  always_ff @(posedge clk) if (!rst_n) begin h <= 0; c <= 0; match <= 0; hits <= 0; end
    else begin match <= hit; if (hit) hits <= hits + 1;
      if (valid) begin h <= e; c <= (hit && !{overlap}) ? 0 : (c == {n} ? c : c + 1); end end""", dict(valid=0.7))


@family
def checksum(r):
    n = r.choice((4, 5, 7))
    poly, init = r.randrange(1, 1 << n) | 1, r.choice((0, (1 << n) - 1))

    def nxt(s, i):
        if i["clear"]:
            return dict(c=init)
        if i["valid"]:
            fb = s["c"] >> (n - 1) ^ i["bit_in"]
            s["c"] = (s["c"] << 1) % (1 << n) ^ (poly if fb else 0)
        return s
    text = (f"Serial remainder register. crc is a {n}-bit register that is {n}'b{init:0{n}b} after reset. At a rising clock edge: if clear is 1, crc becomes "
            f"{n}'b{init:0{n}b} and bit_in is ignored. Otherwise, if valid is 1, crc moves left by one with a 0 coming in, and if the exclusive or of "
            f"bit_in and the old highest bit of crc is 1, the moved value is also combined by exclusive or with {n}'b{poly:0{n}b}. "
            "Otherwise crc keeps its value. zero is 1 exactly when crc is 0.")
    return make("serial_remainder", [("clear", 1), ("valid", 1), ("bit_in", 1)], [("crc", n), ("zero", 1)], text,
                lambda: dict(c=init), nxt, lambda s: (s["c"], int(s["c"] == 0)), f"""
  assign zero = crc == 0;
  always_ff @(posedge clk) if (!rst_n || clear) crc <= {n}'d{init};
    else if (valid) crc <= {{crc[{n-2}:0], 1'b0}} ^ ((crc[{n-1}] ^ bit_in) ? {n}'d{poly} : {n}'d0);""", dict(clear=0.03, valid=0.7))


@family
def up_down_counter(r):
    w, top, wrap = r.choice(((3, 5), (4, 9), (4, 11), (4, 15))) + (r.choice((0, 1)),)

    def nxt(s, i):
        s["e"] = 0
        if i["load"]:
            s["c"] = min(i["value"], top)
        elif i["en"]:
            end = top if i["up"] else 0
            if s["c"] == end:
                s["e"] = 1
                s["c"] = top - end if wrap else end
            else:
                s["c"] += 1 if i["up"] else -1
        return s
    text = (f"Up and down counter from 0 to {top}, 0 after reset. At a rising clock edge: if load is 1, count takes value, or {top} if value is "
            f"greater than {top}. Otherwise, if en is 1, count goes up by 1 when up is 1 and down by 1 when up is 0. "
            + (f"Up from {top} goes to 0 and down from 0 goes to {top}. " if wrap else f"It stays at {top} when it should go up from there, and at 0 when it should go down from there. ")
            + f"limit is a register: it is 1 in a cycle exactly when the edge before it was asked, without load, to count up from {top} or down from 0.")
    return make("up_down_counter", [("load", 1), ("value", w), ("en", 1), ("up", 1)], [("count", w), ("limit", 1)], text,
                lambda: dict(c=0, e=0), nxt, lambda s: (s["c"], s["e"]), f"""
  wire at = up ? count == {top} : count == 0;
  always_ff @(posedge clk) if (!rst_n) begin count <= 0; limit <= 0; end
    else begin limit <= !load && en && at;
      if (load) count <= {'value' if top == (1 << w) - 1 else f'value > {top} ? {top} : value'};
      else if (en) begin if (at) count <= {wrap} ? (up ? 0 : {top}) : count; else count <= up ? count + 1 : count - 1; end end""",
                dict(load=0.05, en=0.8, up="hold"))


@family
def handshake_delay(r):
    w, d = r.choice((4, 8)), r.choice((1, 2, 3, 4, 6))

    def nxt(s, i):
        if s["st"] == 0:
            if i["in_valid"]:
                s.update(st=1, c=d, q=i["in_data"])
        elif s["st"] == 1:
            s["c"] -= 1
            s["st"] = 1 if s["c"] else 2
        elif i["out_ready"]:
            s["st"] = 0
        return s
    text = (f"One-entry delay stage with handshakes. When empty, in_ready is 1 and out_valid is 0. If in_valid is 1 at a rising clock edge while in_ready is "
            f"1, in_data is captured and in_ready is 0 from the next cycle. After this edge there {'is exactly 1 cycle' if d == 1 else f'are exactly {d} cycles'} with both in_ready "
            "and out_valid at 0, and then out_valid is 1 and out_data shows the value. Both stay until an edge where out_ready is 1 while "
            "out_valid is 1. In the cycle after that edge, out_valid is 0 and in_ready is 1. While out_valid is 0, out_data is unspecified.")
    return make("handshake_delay", [("in_valid", 1), ("in_data", w), ("out_ready", 1)],
                [("in_ready", 1), ("out_valid", 1), ("out_data", w)], text, lambda: dict(st=0, c=0, q=0), nxt,
                lambda s: (int(s["st"] == 0), int(s["st"] == 2), s["q"] if s["st"] == 2 else None), f"""
  logic [1:0] st; logic [2:0] c; assign in_ready = st == 0; assign out_valid = st == 2;
  always_ff @(posedge clk) if (!rst_n) begin st <= 0; c <= 0; out_data <= 0; end
    else case (st)
      0: if (in_valid) begin st <= 1; c <= {d}; out_data <= in_data; end
      1: begin c <= c - 1; if (c == 1) st <= 2; end
      default: if (out_ready) st <= 0; endcase""", dict(in_valid=0.6, out_ready=0.4))


@family
def serial_multiplier(r):
    w = r.choice((3, 4, 5, 6, 7))

    def nxt(s, i):
        s["v"] = 0
        if s["n"]:
            s["n"] -= 1
            if not s["n"]:
                s.update(v=1, q=s["p"])
        elif i["start"]:
            s.update(n=w, p=i["a"] * i["b"])
        return s
    text = (f"Unsigned multiplier for {w}-bit numbers that takes {w} cycles. If start is 1 at a rising clock edge while busy is 0, a and b are captured, "
            f"and busy is 1 for the next {w} cycles. In the cycle after them, busy is 0, done is 1 for one cycle, and product holds the {2*w}-bit "
            "result, which stays until the next result is ready. product is 0 after reset and does not change while busy is 1. start is "
            "ignored while busy is 1 and accepted in the cycle where done is 1. The design should add one partial product per "
            "cycle, not use a full multiplier.")
    return make("serial_multiplier", [("start", 1), ("a", w), ("b", w)], [("busy", 1), ("done", 1), ("product", 2 * w)], text,
                lambda: dict(n=0, p=0, q=0, v=0), nxt, lambda s: (int(s["n"] > 0), s["v"], s["q"]), f"""
  logic [{2*w-1}:0] x, p; logic [{w-1}:0] y; logic [2:0] n; assign busy = n != 0; wire [{2*w-1}:0] e = p + (y[0] ? x : 0);
  always_ff @(posedge clk) if (!rst_n) begin x <= 0; y <= 0; p <= 0; n <= 0; done <= 0; product <= 0; end
    else begin done <= 0;
      if (busy) begin p <= e; x <= x << 1; y <= y >> 1; n <= n - 1; if (n == 1) begin done <= 1; product <= e; end end
      else if (start) begin x <= a; y <= b; p <= 0; n <= {w}; end end""", dict(start=0.3))


@family
def stretcher(r):
    n, retrig, delay = r.choice((3, 4, 6)), r.choice((0, 1)), r.choice((0, 2))

    def nxt(s, i):
        if i["hit"] and (retrig or not (s["c"] or s["w"])):
            s.update(w=delay, c=n)
        elif s["w"]:
            s["w"] -= 1
        elif s["c"]:
            s["c"] -= 1
        return s
    text = (f"Pulse stretcher. After reset, q is 0. If hit is 1 at a rising clock edge while the module is idle, "
            + (f"q stays 0 for the next {delay} cycles and is then" if delay else "q is, from the next cycle,") + f" 1 for {n} cycles. The module is idle again in the cycle after them. "
            + (f"A hit while it is not idle starts the whole sequence again from that edge{', so q goes to 0 first' if delay else ''}." if retrig else "A hit while it is not idle is ignored."))
    return make("stretcher", [("hit", 1)], [("q", 1)], text, lambda: dict(c=0, w=0), nxt, lambda s: (int(s["c"] > 0 and not s["w"]),), f"""
  logic [2:0] c, w; assign q = c != 0 && w == 0;
  always_ff @(posedge clk) if (!rst_n) begin c <= 0; w <= 0; end
    else if (hit && ({retrig} || c == 0)) begin c <= {n}; w <= {delay}; end
    else if (w != 0) w <= w - 1; else if (c != 0) c <= c - 1;""", dict(hit=0.12))


@family
def sequencer(r):
    lens = [r.randrange(1, 5) for _ in range(3)]
    levels = r.sample(range(1, 8), 3)
    loop = r.choice((0, 1))

    def nxt(s, i):
        if i["abort"]:
            return dict(k=0, c=0, d=0)
        s["d"] = 0
        if not s["k"]:
            return dict(k=1, c=lens[0], d=0) if i["run"] else s
        s["c"] -= 1
        if not s["c"]:
            if s["k"] < 3:
                s.update(k=s["k"] + 1, c=lens[s["k"]])
            else:
                s.update(k=1, c=lens[0], d=1) if loop and i["run"] else s.update(k=0, d=1)
        return s
    a, b, c = levels
    text = ("Three-step output sequencer. When idle, drive is 3'b000. If run is 1 at a rising clock edge while idle, the sequence starts in the next cycle: "
            f"drive is 3'b{a:03b} for {lens[0]}, then 3'b{b:03b} for {lens[1]}, then 3'b{c:03b} for {lens[2]} cycles (each number counts clock cycles). "
            + ("If run is 1 at the edge that ends the last of these cycles, the sequence starts again at once, without an idle cycle; if run is 0, the module becomes idle. "
               if loop else "The module is then idle for at least one cycle, and run is ignored until it is idle. ")
            + "finished is 1 for the one cycle after the last cycle of a complete sequence. If abort is 1 at any edge, the module is idle in the next cycle "
            "with finished at 0, even if run is 1 or the sequence would end at that edge.")
    return make("sequencer", [("run", 1), ("abort", 1)], [("drive", 3), ("finished", 1)], text, lambda: dict(k=0, c=0, d=0), nxt,
                lambda s: ((0, *levels)[s["k"]], s["d"]), f"""
  logic [1:0] k; logic [2:0] c; assign drive = k == 1 ? {a} : k == 2 ? {b} : k == 3 ? {c} : 0;
  always_ff @(posedge clk) if (!rst_n || abort) begin k <= 0; c <= 0; finished <= 0; end
    else begin finished <= 0;
      if (k == 0) begin if (run) begin k <= 1; c <= {lens[0]}; end end
      else if (c != 1) c <= c - 1;
      else case (k) 1: begin k <= 2; c <= {lens[1]}; end 2: begin k <= 3; c <= {lens[2]}; end
        default: begin finished <= 1; k <= ({loop} && run) ? 1 : 0; c <= {lens[0]}; end endcase end""", dict(run=0.4, abort=0.03))


@family
def pulse_code(r):
    w, unit, gap = r.choice((2, 3, 4)), r.choice((1, 2, 3)), r.choice((1, 2, 4))

    def nxt(s, i):
        if s["h"] or s["l"]:
            if s["h"]:
                s["h"] -= 1
            else:
                s["l"] -= 1
        elif i["valid"]:
            s = dict(h=(i["value"] + 1) * unit, l=gap)
        return s
    text = (f"Pulse length encoder. When idle, line is 0 and ready is 1. If valid is 1 at a rising clock edge while ready is 1, value is captured, "
            f"and from the next cycle ready is 0 and line is 1 for {'value+1' if unit == 1 else f'{unit}*(value+1)'} cycles. line is then 0 for {gap} "
            f"cycle{'s' if gap > 1 else ''} with ready still 0. ready is 1 again in the cycle after that, and a new value is accepted in this cycle. "
            "valid is ignored while ready is 0.")
    return make("pulse_code", [("valid", 1), ("value", w)], [("line", 1), ("ready", 1)], text, lambda: dict(h=0, l=0), nxt,
                lambda s: (int(s["h"] > 0), int(not s["h"] and not s["l"])), f"""
  logic [6:0] h; logic [2:0] l; assign line = h != 0; assign ready = h == 0 && l == 0;
  always_ff @(posedge clk) if (!rst_n) begin h <= 0; l <= 0; end
    else if (h != 0) h <= h - 1; else if (l != 0) l <= l - 1;
    else if (valid) begin h <= ({{4'd0, value}} + 7'd1) * {unit}; l <= {gap}; end""", dict(valid=0.3))


@family
def packer(r):
    w, n, first = r.choice(((2, 3), (4, 2), (3, 4), (4, 3), (2, 4))) + (r.choice((0, 1)),)

    def nxt(s, i):
        take = i["in_valid"] and (not s["v"] or i["out_ready"])
        if s["v"] and i["out_ready"]:
            s.update(v=0, q=())
        if take:
            s["q"] = (*s["q"], i["in_data"])
            s["v"] = int(len(s["q"]) == n)
        return s

    def out(s):
        parts = s["q"] if first else s["q"][::-1]
        return s["v"], sum(x << (w * (n - 1 - k)) for k, x in enumerate(parts)) if s["v"] else None, len(s["q"]) % n
    c = (n - 1).bit_length()
    text = (f"Word packer. It joins {n} parts of {w} bits into one word of {n * w} bits. The first part of a word goes to its {'highest' if first else 'lowest'} {w} bits "
            f"and later parts follow in order. A part is taken at a rising clock edge where in_valid is 1 and either out_valid is 0 or out_ready is 1. "
            "out_valid is 1 from the cycle after the last part of a word is taken until an edge where out_ready is 1. At that same edge the first part of the "
            "next word may be taken. While out_valid is 1, out_word holds the word; otherwise out_word is unspecified. held is the number of parts of "
            "an incomplete word that are stored, and is 0 while out_valid is 1. in_valid at an edge where a part cannot be taken has no effect.")
    return make("packer", [("in_valid", 1), ("in_data", w), ("out_ready", 1)], [("out_valid", 1), ("out_word", n * w), ("held", c)], text,
                lambda: dict(q=(), v=0), nxt, out, f"""
  wire take = in_valid && (!out_valid || out_ready);
  always_ff @(posedge clk) if (!rst_n) begin out_valid <= 0; out_word <= 0; held <= 0; end
    else begin if (out_ready) out_valid <= 0;
      if (take) begin out_word <= {f'{{out_word[{(n-1)*w-1}:0], in_data}}' if first else f'{{in_data, out_word[{n*w-1}:{w}]}}'};
        if (held == {n-1}) begin held <= 0; out_valid <= 1; end else held <= held + 1; end end""", dict(in_valid=0.7, out_ready=0.5))


@family
def grid_scanner(r):
    a, b = r.choice(((3, 4), (5, 3), (4, 6), (7, 2), (6, 5)))
    snake = r.choice((0, 1))

    def nxt(s, i):
        s["e"] = 0
        if i["home"]:
            return dict(x=0, y=0, e=0)
        if i["step"]:
            back = snake and s["y"] & 1
            if s["x"] == (0 if back else a - 1):
                s["e"] = int(s["y"] == b - 1)
                s["y"] = 0 if s["e"] else s["y"] + 1
                s["x"] = s["x"] if snake and not s["e"] else 0
            else:
                s["x"] += -1 if back else 1
        return s
    text = (f"Position generator for a grid of {a} columns and {b} rows. x and y are 0 after reset. At a rising clock edge: if home is 1, x and y become 0. Otherwise, if step is "
            + (f"1, the position moves on by one. In rows with an even y, x goes up; in rows with an odd y, x goes down. At the end of a row (x is {a-1} in an even row, 0 in an odd "
               "row) a step keeps x and adds 1 to y. " if snake else f"1, x goes up by 1, and after x = {a-1} it returns to 0 while y goes up by 1. ")
            + f"A step at the end of the last row (y = {b-1}) sets x and y to 0, and wrap is 1 for the one cycle after that edge. wrap is 0 in all other cycles.")
    return make("grid_scanner", [("home", 1), ("step", 1)], [("x", 3), ("y", 3), ("wrap", 1)], text, lambda: dict(x=0, y=0, e=0), nxt,
                lambda s: (s["x"], s["y"], s["e"]), f"""
  wire back = {snake} && y[0]; wire fin = x == (back ? 0 : {a-1});
  always_ff @(posedge clk) if (!rst_n || home) begin x <= 0; y <= 0; wrap <= 0; end
    else begin wrap <= 0; if (step) begin
      if (fin) begin if (y == {b-1}) begin x <= 0; y <= 0; wrap <= 1; end else begin y <= y + 1; if (!{snake}) x <= 0; end end
      else x <= back ? x - 1 : x + 1; end end""", dict(home=0.01, step=0.85))


@family
def rate_accumulator(r):
    w = r.choice((3, 4, 5))
    clr = r.choice((0, 1))

    def nxt(s, i):
        if clr and i["zero"]:
            return dict(a=0, c=0)
        t = s["a"] + i["rate"]
        return dict(a=t % (1 << w), c=t >> w)
    text = (f"Fractional rate generator. acc is a {w}-bit register that is 0 after reset. At every rising clock edge "
            + ("where zero is 0, " if clr else "") + f"rate is added to it and only the low {w} bits of the sum are kept. pulse is a register: it is 1 in a cycle exactly when the "
            f"addition at the edge before gave a sum of {1 << w} or more." + (" At an edge where zero is 1, acc and pulse become 0 instead." if clr else ""))
    return make("rate_accumulator", [("rate", w)] + ([("zero", 1)] if clr else []), [("acc", w), ("pulse", 1)], text, lambda: dict(a=0, c=0), nxt,
                lambda s: (s["a"], s["c"]), f"""
  always_ff @(posedge clk) if (!rst_n{' || zero' if clr else ''}) begin acc <= 0; pulse <= 0; end
    else {{pulse, acc}} <= acc + rate + {w+1}'d0;""", dict(rate="hold", zero=0.03))


@family
def credit_gate(r):
    top, start = r.choice(((3, 3), (5, 0), (6, 6), (7, 4), (4, 1)))

    def nxt(s, i):
        go = i["req"] and s["c"] > 0
        s["c"] = min(top, s["c"] + i["give"] - int(bool(go)))
        s["g"], s["d"] = int(bool(go)), (s["d"] + int(bool(i["req"] and not go))) & 7
        return s
    text = (f"Credit gate. credits is a register with a value from 0 to {top}, and is {start} after reset. At a rising clock edge, req at 1 is granted if credits is not 0 before the edge, and uses "
            f"one credit. give at 1 adds one credit. If both happen at one edge, credits stays the same. credits never goes above {top}: a give at {top} without a granted "
            "req is lost. A give at an edge where credits is 0 does not help a req at the same edge. grant is a register that is 1 for the one cycle after an edge "
            "with a granted req. denied is a 3-bit register, 0 after reset, that counts req edges without a grant and wraps from 7 to 0.")
    return make("credit_gate", [("req", 1), ("give", 1)], [("credits", 3), ("grant", 1), ("denied", 3)], text, lambda: dict(c=start, g=0, d=0), nxt,
                lambda s: (s["c"], s["g"], s["d"]), f"""
  wire go = req && credits != 0;
  always_ff @(posedge clk) if (!rst_n) begin credits <= {start}; grant <= 0; denied <= 0; end
    else begin grant <= go; if (req && !go) denied <= denied + 1;
      if (go && !give) credits <= credits - 1; else if (give && !go && credits != {top}) credits <= credits + 1; end""", dict(req=0.5, give=0.4))


@family
def majority_sampler(r):
    period, mid = r.choice(((8, 4), (6, 3), (10, 5), (7, 3)))

    def nxt(s, i):
        s["v"] = 0
        if not i["run"]:
            return dict(s, c=0, h=())
        if mid - 1 <= s["c"] <= mid + 1:
            s["h"] = (*s["h"], i["line"])
        if s["c"] == period - 1:
            s.update(v=1, q=int(sum(s["h"]) >= 2), c=0, h=())
        else:
            s["c"] += 1
        return s
    text = (f"Majority sampler. A counter is 0 after reset. At a rising clock edge where run is 0, it becomes 0 and all samples taken so far are dropped. At an edge where run is 1, "
            f"the module samples line if the counter is {mid-1}, {mid} or {mid+1} before the edge, and the counter goes up by 1 or, from {period-1}, returns to 0. "
            f"At the edge where it returns to 0 from {period-1}, value takes the level that at least two of the three samples of this period had, and valid is 1 for the "
            "one cycle after that edge. value is 0 after reset and otherwise keeps its value. valid is 0 in all other cycles.")
    return make("majority_sampler", [("run", 1), ("line", 1)], [("value", 1), ("valid", 1)], text, lambda: dict(c=0, h=(), q=0, v=0), nxt,
                lambda s: (s["q"], s["v"]), f"""
  logic [3:0] c; logic [1:0] n; wire smp = c >= {mid-1} && c <= {mid+1}; wire [1:0] m = n + (smp && line);
  always_ff @(posedge clk) if (!rst_n) begin c <= 0; n <= 0; value <= 0; valid <= 0; end
    else begin valid <= 0;
      if (!run) begin c <= 0; n <= 0; end
      else if (c == {period-1}) begin c <= 0; n <= 0; valid <= 1; value <= m >= 2; end
      else begin c <= c + 1; n <= m; end end""", dict(run=0.97))


@family
def turnaround(r):
    pre, post = r.choice((1, 2, 3)), r.choice((0, 1, 2, 4))

    def nxt(s, i):
        k = s["k"]
        if k == 0:
            return dict(k=1, c=pre) if i["request"] else s
        if k == 1:
            return dict(k=1, c=s["c"] - 1) if s["c"] > 1 else dict(k=2, c=0)
        if k == 2:
            return s if not i["last"] else dict(k=3, c=post) if post else dict(k=0, c=0)
        return dict(k=3, c=s["c"] - 1) if s["c"] > 1 else dict(k=0, c=0)
    text = (f"Driver enable control for a shared wire. When idle, enable and send are 0 and idle is 1. If request is 1 at a rising clock edge while idle, enable is 1 from the next cycle with send "
            f"at 0 for {pre} cycle{'s' if pre > 1 else ''}, and after that send is 1. send stays 1 until an edge where last is 1 while send is 1. "
            + (f"From the next cycle send is 0 and enable stays 1 for {post} more cycle{'s' if post > 1 else ''}, and then the module is idle. " if post else "In the next cycle the module is idle. ")
            + "last is ignored while send is 0, and request is ignored while the module is not idle.")
    return make("turnaround", [("request", 1), ("last", 1)], [("enable", 1), ("send", 1), ("idle", 1)], text, lambda: dict(k=0, c=0), nxt,
                lambda s: (int(s["k"] > 0), int(s["k"] == 2), int(s["k"] == 0)), f"""
  logic [1:0] k; logic [2:0] c; assign enable = k != 0; assign send = k == 2; assign idle = k == 0;
  always_ff @(posedge clk) if (!rst_n) begin k <= 0; c <= 0; end
    else case (k)
      0: if (request) begin k <= 1; c <= {pre}; end
      1: if (c == 1) k <= 2; else c <= c - 1;
      2: if (last) begin k <= {3 if post else 0}; c <= {post}; end
      default: if (c == 1) k <= 0; else c <= c - 1; endcase""", dict(request=0.4, last=0.2))


def _scenarios(contract, bias, seed):
    """Resets, single events and long random runs. Every input can change at any clock."""
    r, out = random.Random(seed), {}
    free = [p for p in contract.inputs if p.name != "rst_n"]

    def draw(p, last, busy):
        b = bias.get(p.name, "data" if p.width > 1 else 0.5)
        if b == "hold":
            return last if r.random() < 0.8 else r.getrandbits(p.width)
        if b == "data":
            return r.choice((r.getrandbits(p.width), r.getrandbits(p.width), 0, 1, (1 << p.width) - 1))
        return int(r.random() < (min(0.95, b * 4) if busy else b))
    for name, n, busy, resets in (("quiet", 60, 0, 0), ("short", 40, 1, 0), ("random_a", 250, 0, 0), ("random_b", 250, 0, 0),
                                  ("busy_a", 200, 1, 0), ("busy_b", 200, 1, 0), ("resets", 250, 0, 0.03)):
        v, rows = {p.name: 0 for p in free}, [dict({p.name: 0 for p in free}, rst_n=0)] * 2
        for k in range(n):
            if name == "quiet":
                v = {p.name: draw(p, v[p.name], 1) if k % 20 == 3 else 0 for p in free}
            else:
                v = {p.name: draw(p, v[p.name], busy) for p in free}
            rows.append(dict(v, rst_n=int(r.random() >= resets)))
        out[name] = rows
    return out


def task(fam, seed):
    """One task. The same family and seed always give the same one."""
    d = FAMILIES[fam](random.Random(f"{fam}{seed}"))
    c = Contract(d["name"], tuple(Port(*p) for p in d["ports"]), d["text"], 1e9, 16.6)
    model = type("Model", (Base,), dict(contract=c, reset=staticmethod(d["reset"]), next=staticmethod(d["next"]), out=staticmethod(d["out"])))
    return Task(f"{fam}-{seed}", fam, c, model, _scenarios(c, d["bias"], seed), c.header() + d["body"] + "\nendmodule\n")


def bank(per_family, families=None):
    """Tasks with different texts, up to per_family of each family."""
    out = []
    for f in families or [f for f in FAMILIES if f not in HELD_OUT]:
        seen = set()
        for seed in range(per_family * 12):
            t = task(f, seed)
            if t.contract.behavior not in seen and len(seen) < per_family:
                seen.add(t.contract.behavior)
                out.append(t)
    return out


def load(id):
    fam, seed = id.rsplit("-", 1)
    return task(fam, int(seed))


if __name__ == "__main__":
    for f in sys.argv[1:] or FAMILIES:
        t = task(f, 0)
        print(f"== {t.id}\n{t.contract.behavior}\n{t.contract.header()}\n")
