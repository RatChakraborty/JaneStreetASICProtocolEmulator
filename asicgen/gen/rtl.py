"""Verilog for a design table: one module per lane, the host link, FIFOs and the pin switch.

An instruction occupies one clock per word. In the clock of its last word it does its first step. A step does its
actions once and then holds until its deadline or pin level. el counts clocks since the last deadline.
"""
from pathlib import Path

from ..tio import mine
from .table import MISC

BLOCKS = Path(__file__).parent / "blocks"
OPS = {"add": "+", "sub": "-", "and": "&", "or": "|", "xor": "^", "shl": "<<", "shr": ">>"}


class LaneRtl:
    def __init__(self, table):
        self.t = table
        self.slots, self.pins, self.ks = {}, {}, {}      # hole number to operand unit, per instruction
        for ins in table.instrs.values():
            for unit, kinds in ((self.slots, "RE"), (self.pins, "P"), (self.ks, "K")):
                unit[ins.name] = {i: n for n, i in enumerate(i for i, f in sorted(ins.fields.items()) if f[0] in kinds)}
        self.n_regs = max(2, *(len(x) for x in self.slots.values()))
        self.n_pins = max(1, *(len(x) for x in self.pins.values()))
        self.n_ks = max(1, *(len(x) for x in self.ks.values()))
        self.n_long = max(sum(f[0] in "KE" for f in i.fields.values()) for i in table.instrs.values())
        self.n_words = max(i.words for i in table.instrs.values())
        self.writes = max(1, *(len(self.written(s)) for i in table.instrs.values() for s in i.steps))

    @staticmethod
    def written(step):
        out = []

        def go(a):
            if a[0] in ("let", "pull") and a[1][2] not in out:
                out.append(a[1][2])
            if a[0] == "if":
                for x in (*a[2][1:], *a[3][1:]):
                    go(x)
        for a in step.acts:
            go(a)
        return out

    def expr(self, ins, t):
        if t[0] == "k":
            return f"16'd{t[1]}"
        if t[0] == "?":
            return f"v{self.slots[ins.name][t[2]]}" if t[1] in "RE" else f"k{self.ks[ins.name][t[2]]}"
        if t[0] == "in":
            return f"{{15'd0, lv{self.pins[ins.name][t[1][2]]}}}"
        if t[0] == "sel":
            _, w, b = ins.fields[t[2]]
            x, y = (self.expr(ins, (o, t[3], t[4])) for o in t[1])
            return f"(w{w}[{b}] ? {y} : {x})"
        a, b = self.expr(ins, t[1]), self.expr(ins, t[2])
        if t[0] == "eq":
            return f"{{15'd0, {a} == {b}}}"
        if t[0] in ("shl", "shr") and t[2][0] == "?":
            b += "[3:0]"
        return f"({a} {OPS[t[0]]} {b})"

    def act(self, ins, a):
        op, reg = a[0], self.slots[ins.name]
        if op in ("set", "oe"):
            p = f"p{self.pins[ins.name][a[1][2]]}"
            e = self.expr(ins, a[2])
            v, d = ("t[0]", "1'b1") if op == "set" else ("1'b0", "t[0]")
            return f"t = {e}; nval[{p}] = {v}; ndrv[{p}] = {d};"
        if op == "let":
            return f"v{reg[a[1][2]]} = {self.expr(ins, a[2])};"
        if op == "pull":
            return f"v{reg[a[1][2]]} = fin;"
        if op == "push":
            return f"fout = {self.expr(ins, a[1])};"
        yes, no = (" ".join(self.act(ins, x) for x in s[1:]) for s in a[2:4])
        return f"if ({self.expr(ins, a[1])} != 16'd0) begin {yes} end else begin {no} end"

    def step(self, ins, n, s):
        out = [f"need_in = 1'b{int(s.has('pull'))}; need_out = 1'b{int(s.has('push'))};"]
        acts = " ".join(self.act(ins, a) for a in s.acts)
        ws = self.written(s)
        # The write addresses are fixed before the values change.
        we = " ".join(f"we[{j}] = 1'b1; wa{j} = a{self.slots[ins.name][i]}[2:0]; wd{j} = v{self.slots[ins.name][i]};"
                      for j, i in enumerate(ws))
        if acts:
            out.append(f"if (!hold) begin {acts} {we} end")
        if s.load:
            out.append(f"ld[{s.load[0]}] = 1'b1; t = {self.expr(ins, s.load[1])};")
        if s.wait and s.wait[0] == "adv":
            out.append(f"is_adv = 1'b1; n = {self.expr(ins, s.wait[1])};")
        elif s.wait:
            out.append(f"is_wait = 1'b1; t = {self.expr(ins, s.wait[2])}; "
                       f"level = lv{self.pins[ins.name][s.wait[1][2]]} == t[0];")
        last = n + 1 == len(ins.steps)
        if s.loop:
            c, first = s.loop
            out.append(f"if (c{c} != 8'd1) begin nphase = 4'd{first}; dec[{c}] = 1'b1; end else ")
            out.append("last = 1'b1;" if last else f"nphase = 4'd{n + 1};")
        else:
            out.append("last = 1'b1;" if last else f"nphase = 4'd{n + 1};")
        return " ".join(out)

    def decode(self):
        rows = []
        for ins in self.t.instrs.values():
            r, longs, count = [], [], 0
            for i, (kind, w, b) in sorted(ins.fields.items()):
                if kind in "RE":
                    n = self.slots[ins.name][i]
                    r.append(f"a{n} = " + (f"w{w}[{b + 3}:{b}];" if kind == "E" else f"{{1'b0, w{w}[{b + 2}:{b}]}};"))
                    longs += [(f"w{w}[{b + 3}:{b}] == 4'd15", f"ea{n}", w)] if kind == "E" else []
                elif kind == "K":
                    n = self.ks[ins.name][i]
                    r.append(f"ka{n} = w{w}[{b + 4}:{b}];")
                    longs.append((f"w{w}[{b + 4}:{b}] == 5'd31", f"eb{n}", w))
                elif kind == "P":
                    r.append(f"p{self.pins[ins.name][i]} = w{w}[{b + self.t.pin_bits - 1}:{b}];")
            r.append(f"total = 3'd{ins.words};")
            for test, idx, _ in longs:
                r.append(f"if ({test}) begin {idx} = total; total = total + 3'd1; end")
            rows.append(f"      5'd{ins.code}: begin {' '.join(r)} end")
        c = self.t.control
        rows.append(f"      5'd{c['djnz']}, 5'd{c['brz']}: a0 = {{1'b0, w0[10:8]}};")
        if self.t.fast:
            rows.append(f"      5'd{c['rep']}: begin a0 = w0[10:7]; if (w0[10:7] == 4'd15) begin ea0 = total; total = total + 3'd1; end end")
        return "\n".join(rows)

    def execute(self):
        rows = []
        for ins in self.t.instrs.values():
            if len(ins.steps) == 1:
                rows.append(f"      5'd{ins.code}: begin {self.step(ins, 0, ins.steps[0])} end")
            else:
                inner = " ".join(f"4'd{n}: begin {self.step(ins, n, s)} end" for n, s in enumerate(ins.steps))
                rows.append(f"      5'd{ins.code}: case (phase) {inner} default: last = 1'b1; endcase")
        c = self.t.control
        rows.append(f"      5'd{c['misc']}: begin last = 1'b1; jump = w0[10:9] == 2'd{MISC['jmp']}; "
                    f"halt = w0[10:9] == 2'd{MISC['halt']}; setmap = w0[10:9] == 2'd{MISC['map']}; end")
        rows.append(f"      5'd{c['djnz']}: begin last = 1'b1; wa0 = a0[2:0]; wd0 = v0 - 16'd1; we[0] = 1'b1; jump = v0 != 16'd1; end")
        rows.append(f"      5'd{c['brz']}: begin last = 1'b1; jump = v0 == 16'd0; end")
        if self.t.fast:
            rows.append(f"      5'd{c['rep']}: begin last = 1'b1; rep = 1'b1; end")
        return "\n".join(rows)

    def text(self):
        t, pb, slots = self.t, self.t.pin_bits, self.t.d["pin_slots"]
        nw = self.n_words + self.n_long
        regs = range(self.n_regs)
        small = " ".join(f"3'd{i}: konst = 16'd{x};" for i, x in enumerate(t.small))
        words = [f"  wire [15:0] w{k} = cnt == 3'd{k} ? ins : b{k};" for k in range(nw)]
        ws = range(self.writes)
        return f"""`default_nettype none
module lane (
    input  wire         clk, rst_n, start, stop,
    input  wire  [7:0]  entry,
    output reg          run,
    output wire         mem_en,
    output wire  [7:0]  mem_addr,
    input  wire  [15:0] ins,
    input  wire  [23:0] pins,
    output reg   [{5 * slots - 1}:0] map,
    output reg   [{slots - 1}:0]  val, drv,
    input  wire  [15:0] fin,
    input  wire         fin_ok, fout_ok,
    output wire         fin_pop, fout_push,
    output reg   [15:0] fout
);
  function [15:0] konst(input [2:0] i); case (i) {small} default: konst = 16'd0; endcase endfunction

  reg [7:0] pc;
  reg [2:0] cnt;                             // words of this instruction before the current one
  reg [3:0] phase;
  reg       hold;                            // the step's actions are done
  reg [15:0] el;
  reg [7:0] c0, c1;
  reg [127:0] r;
{chr(10).join(f"  reg [15:0] b{k};" for k in range(nw))}
{chr(10).join(words)}
  wire [31:0] level_of = {{8'hff, pins}};

  // operands
  wire [4:0] op = w0[15:11];
  reg [2:0] total;
{chr(10).join(f"  reg [3:0] a{i}; reg [2:0] ea{i}; reg [15:0] o{i};" for i in regs)}
{chr(10).join(f"  reg [4:0] ka{i}; reg [2:0] eb{i}; reg [15:0] k{i};" for i in range(self.n_ks))}
{chr(10).join(f"  reg [{pb - 1}:0] p{i}; wire [4:0] cp{i} = map[5 * p{i} +: 5]; wire lv{i} = level_of[cp{i}];" for i in range(self.n_pins))}
  always @* begin
    total = 3'd1;
    {" ".join(f"a{i} = 4'd0; ea{i} = 3'd0;" for i in regs)}
    {" ".join(f"ka{i} = 5'd0; eb{i} = 3'd0;" for i in range(self.n_ks))} {" ".join(f"p{i} = {pb}'d0;" for i in range(self.n_pins))}
    case (op)
{self.decode()}
      default: ;
    endcase
  end
  reg [15:0] lit [0:7];
  integer q;
  always @* begin
    for (q = 0; q < 8; q = q + 1) lit[q] = 16'd0;
    {" ".join(f"lit[{k}] = w{k};" for k in range(nw))}
    {" ".join(f"o{i} = !a{i}[3] ? r[16 * a{i}[2:0] +: 16] : a{i}[2:0] == 3'd7 ? lit[ea{i}] : konst(a{i}[2:0]);" for i in regs)}
    {" ".join(f"k{i} = ka{i} == 5'd31 ? lit[eb{i}] : {{11'd0, ka{i}}};" for i in range(self.n_ks))}
  end

  // one step
{chr(10).join(f"  reg [15:0] v{i};" for i in regs)}
{chr(10).join(f"  reg [2:0] wa{j}; reg [15:0] wd{j};" for j in ws)}
  reg [{self.writes - 1}:0] we;
  reg [15:0] t, n;
  reg [{slots - 1}:0] nval, ndrv;
  reg [3:0] nphase;
  reg [1:0] ld, dec;
  reg need_in, need_out, is_adv, is_wait, level, last, jump, halt, setmap, rep;
  always @* begin
    {" ".join(f"v{i} = o{i};" for i in regs)}
    {" ".join(f"wa{j} = 3'd0; wd{j} = 16'd0;" for j in ws)}
    we = 0; t = 16'd0; n = 16'd0; nval = val; ndrv = drv; nphase = 4'd0; ld = 2'd0; dec = 2'd0; fout = 16'd0;
    need_in = 0; need_out = 0; is_adv = 0; is_wait = 0; level = 0; last = 0; jump = 0; halt = 0; setmap = 0; rep = 0;
    case (op)
{self.execute()}
      default: last = 1'b1;
    endcase
  end

  wire ready = run & cnt + 3'd1 == total;
  wire starve = ready & ~hold & need_in & ~fin_ok;
  wire fire = ready & ~hold & ~starve & ~(need_out & ~fout_ok);
  assign fin_pop = fire & need_in;
  assign fout_push = fire & need_out;
  wire [16:0] left = {{1'b0, el}} - {{1'b0, n}};
  wire done = (fire | ready & hold) & (is_adv ? ~left[16] : is_wait ? level : 1'b1);
  wire finish = done & last;

  // loops without a closing instruction, two deep. A count of 0 never ends.
  reg [7:0] s0, e0, n0, s1, e1, n1;
  reg [1:0] act;
  wire at1 = act[1] & pc == e1;
  wire at0 = act[0] & ~act[1] & pc == e0;
  wire again = at1 & n1 != 8'd1 | at0 & n0 != 8'd1;
  wire [7:0] inc = pc + 8'd1;
  wire [7:0] npc = jump ? w0[7:0] : again ? (at1 ? s1 : s0) : inc;
  wire move = run & (~ready | finish & ~halt);
  assign mem_en = start | move;
  assign mem_addr = start ? entry : ready ? npc : inc;

  always @(posedge clk or negedge rst_n)
    if (!rst_n) begin
      run <= 0; pc <= 0; cnt <= 0; phase <= 0; hold <= 0; el <= 0; c0 <= 0; c1 <= 0; r <= 0; map <= 0; val <= 0; drv <= 0;
      s0 <= 0; e0 <= 0; n0 <= 0; s1 <= 0; e1 <= 0; n1 <= 0; act <= 0;
      {" ".join(f"b{k} <= 0;" for k in range(nw))}
    end else if (stop | start) begin
      run <= start; pc <= entry; cnt <= 0; phase <= 0; hold <= 0; el <= 0; act <= 0;
      if (stop) drv <= 0;
    end else if (run) begin
      el <= starve ? 16'd0 : done & is_adv ? left[15:0] + 16'd1 : done & is_wait ? 16'd1 : &el ? el : el + 16'd1;
      hold <= ready & (hold | fire) & ~done;
      if (move) pc <= mem_addr;
      if (!ready) begin
        cnt <= cnt + 3'd1;
        case (cnt) {" ".join(f"3'd{k}: b{k} <= ins;" for k in range(nw))} default: ; endcase
      end
      if (fire) begin
        val <= nval; drv <= ndrv;
        {" ".join(f"if (we[{j}]) r[16 * wa{j} +: 16] <= wd{j};" for j in ws)}
        if (ld[0]) c0 <= t[7:0];
        if (ld[1]) c1 <= t[7:0];
        if (setmap) map[5 * w0[{4 + pb}:5] +: 5] <= w0[4:0];
      end
      if (done) begin
        phase <= last ? 4'd0 : nphase;
        if (dec[0]) c0 <= c0 - 8'd1;
        if (dec[1]) c1 <= c1 - 8'd1;
      end
      if (finish) begin
        cnt <= 0;
        if (halt) run <= 0;
        if (at1 & n1 != 8'd0) begin n1 <= n1 - 8'd1; if (n1 == 8'd1) act[1] <= 0; end
        if (at0 & n0 != 8'd0) begin n0 <= n0 - 8'd1; if (n0 == 8'd1) act[0] <= 0; end
        if (rep & ~act[0]) begin act[0] <= 1; s0 <= inc; e0 <= pc + {{1'b0, w0[6:0]}}; n0 <= v0[7:0]; end
        if (rep & act[0]) begin act[1] <= 1; s1 <= inc; e1 <= pc + {{1'b0, w0[6:0]}}; n1 <= v0[7:0]; end
      end
    end
endmodule
`default_nettype wire
"""


def queues(k, depth):
    """The two queues between lane k and the host: small ones made of flops, or deep ones in a memory of their own."""
    if depth == 128:
        return f"""  deep deep{k} (.clk(clk), .rst_n(rst), .start(start[{k}]), .stop(stop[{k}]), .hpush(hpush[{k}]), .hpop(hpop[{k}]), .d(word),
      .head(head[{16 * k} +: 16]), .waiting(oc{k}), .free(ic{k}), .pop(pop{k}), .push(push{k}), .fout(fo{k}), .fin(fi{k}),
      .fin_ok(ok{k}), .fout_ok(room{k}));
  assign status[{16 * k} +: 16] = {{run{k}, 3'd0, oc{k}, 4'd0, ic{k}}};"""
    return f"""  fifo #(.DEPTH({depth})) in{k} (.clk(clk), .rst_n(rst), .push(hpush[{k}]), .pop(pop{k}), .d(word), .q(fi{k}), .ok(ok{k}),
      .room(), .count(ic{k}));
  fifo #(.DEPTH({depth})) out{k} (.clk(clk), .rst_n(rst), .push(push{k}), .pop(hpop[{k}]), .d(fo{k}), .q(head[{16 * k} +: 16]),
      .ok(), .room(room{k}), .count(oc{k}));
  assign status[{16 * k} +: 16] = {{run{k}, 3'd0, oc{k}, 4'd0, 4'd{depth} - ic{k}}};"""


def top(table):
    n, s, depth = table.lanes, table.d["pin_slots"], table.d["fifo"]
    lanes = "\n".join(f"""
  wire [15:0] ins{k}, fi{k}, fo{k}; wire [7:0] ma{k}; wire me{k}, ok{k}, room{k}, pop{k}, push{k}, run{k};
  wire [3:0] ic{k}, oc{k};
  wire hw{k} = store & addr[9:8] == 2'd{k};
  sram_256x16 mem{k} (.clk(clk), .rst_n(rst), .en(me{k} | hw{k}), .we(hw{k}), .addr(hw{k} ? addr[7:0] : ma{k}),
                      .wdata(word), .rdata(ins{k}));
  lane lane{k} (.clk(clk), .rst_n(rst), .start(start[{k}]), .stop(stop[{k}]), .entry(word[7:0]), .run(run{k}),
      .mem_en(me{k}), .mem_addr(ma{k}), .ins(ins{k}), .pins(level), .map(map[{5 * s * k} +: {5 * s}]),
      .val(val[{s * k} +: {s}]), .drv(drv[{s * k} +: {s}]), .fin(fi{k}), .fin_ok(ok{k}), .fout_ok(room{k}),
      .fin_pop(pop{k}), .fout_push(push{k}), .fout(fo{k}));
{queues(k, depth)}""" for k in range(n))
    return f"""`default_nettype none
module tt_um_protocol_emulator (
    input  wire [7:0] ui_in, output wire [7:0] uo_out,
    input  wire [7:0] uio_in, output wire [7:0] uio_out, output wire [7:0] uio_oe,
    input  wire ena, input wire clk, input wire rst_n
);
  // reset ends on a clock edge
  reg [1:0] rs;
  always @(posedge clk or negedge rst_n) if (!rst_n) rs <= 0; else rs <= {{rs[0], 1'b1}};
  wire rst = rs[1];
  reg [23:0] meta, level;
  always @(posedge clk or negedge rst) if (!rst) begin meta <= 0; level <= 0; end
    else begin meta <= {{uio_in, uo_out, ui_in}}; level <= meta; end

  wire miso, store; wire [9:0] addr; wire [15:0] word; wire [{n - 1}:0] start, stop, hpush, hpop;
  wire [{16 * n - 1}:0] head, status;
  host #(.LANES({n})) host (.clk(clk), .rst_n(rst), .sck(ui_in[0]), .cs(ui_in[1]), .mosi(ui_in[2]), .miso(miso),
      .word(word), .store(store), .addr(addr), .start(start), .stop(stop), .push(hpush), .pop(hpop), .head(head),
      .status(status));
  wire [{5 * s * n - 1}:0] map; wire [{s * n - 1}:0] val, drv;
{lanes}

  // pin switch: a pin is low if any lane drives it low
  reg [23:0] on, low;
  integer i;
  always @* begin
    on = 24'd0; low = 24'd0;
    for (i = 0; i < {s * n}; i = i + 1)
      if (drv[i] && map[5 * i +: 5] < 5'd24) begin
        on[map[5 * i +: 5]] = 1'b1;
        if (!val[i]) low[map[5 * i +: 5]] = 1'b1;
      end
  end
  assign uo_out = {{~low[15:9], miso}};
  assign uio_out = ~low[23:16];
  assign uio_oe = on[23:16];
  wire unused = &{{ena, on[15:0], low[8:0], 1'b0}};
endmodule
`default_nettype wire
"""


def generate(table):
    """{file name: Verilog}"""
    out = {"lane.sv": LaneRtl(table).text(), "top.sv": top(table)}
    return out | {p.name: p.read_text() for p in sorted(BLOCKS.glob("*.sv")) if p.stem != "deep" or table.d["fifo"] == 128}
