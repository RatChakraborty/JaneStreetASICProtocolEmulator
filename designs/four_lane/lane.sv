// One lane: a processor that runs one 16-bit instruction per clock and times pins to the clock.
//
// The instruction being executed is the memory's output, and the next address is chosen in the
// same clock, so a branch costs the same taken or not. "el" counts clocks since the last
// deadline. Instructions that wait for a deadline subtract its length, so lateness never adds up.
`default_nettype none
module lane (
    input  wire         clk, rst_n,
    input  wire         start, stop,
    input  wire  [7:0]  entry,
    output logic        run,
    output logic        late,
    output wire         mem_en,
    output wire  [7:0]  mem_addr,
    input  wire  [15:0] ins,
    input  wire  [23:0] pins,       // synchronized levels of all chip pins
    output logic [39:0] map,        // chip pin of each of the 8 lane pins
    output logic [7:0]  val, drv,
    output logic [4:0]  bus_base,
    output logic [7:0]  bus_val,
    output logic        bus_drv,
    input  wire  [15:0] fin,
    input  wire         fin_ok, fout_ok,
    output wire         fin_pop, fout_push,
    output wire  [15:0] fout,
    input  wire  [7:0]  events,
    output wire  [7:0]  ev_set, ev_clr
);
  logic [15:0] r [8];
  logic [7:0]  pc, od;
  logic [15:0] el, tick;
  logic        waited, par, flag;

  // ---- decode
  wire [2:0] cls = ins[15:13];
  wire c_shift = cls == 0, c_set = cls == 1, c_wait = cls == 2, c_misc = cls == 3;
  wire c_alu = cls == 4, c_imm = cls == 5, c_li = cls == 6, c_br = cls == 7;
  wire       timed = (c_shift | c_set) & ins[9];
  wire       adv_i = c_misc & ~ins[12];
  wire [2:0] sub = ins[11:9];
  wire       sys = c_misc & ins[12] & sub == 3;
  wire [2:0] fn = ins[8:6];
  wire       adv = adv_i | (c_misc & ins[12] & sub == 0);
  wire       ext = c_br & ins[12:10] == 7;           // long-immediate and register functions
  wire       xfn = ext & ins[6];

  wire [2:0] ia = c_alu ? ins[5:3] : (c_imm | c_br) ? ins[9:7] : ins[2:0];
  wire [15:0] a = r[ia], b = r[ins[2:0]];
  wire [2:0] pin = ins[5:3];

  // ---- lane pins
  logic [7:0] in;
  always_comb for (int i = 0; i < 8; i++) in[i] = pins[map[5*i +: 5] < 24 ? map[5*i +: 5] : 5'd0];
  logic [7:0] bus_in;
  always_comb for (int i = 0; i < 8; i++) begin
    logic [4:0] p;
    p = bus_base + 5'(i);
    bus_in[i] = pins[p < 24 ? p : 5'd0];
  end

  // ---- waiting
  wire [15:0] amount = timed ? tick : adv_i ? {4'b0, ins[11:0]} : a;
  wire [17:0] spare = {2'b0, el} + {17'b0, adv} - {2'b0, amount};   // negative while early
  wire level_ok = in[pin] == ins[12];
  wire timeout = ins[10] & el >= a;
  wire pull = sys & fn == 0, push = sys & fn == 1, evw = sys & fn == 6;
  wire blocked = c_wait ? ~(level_ok | timeout) : (pull & ~fin_ok) | (push & ~fout_ok) | (evw & ~events[pin]);
  wire stall = blocked | ((timed | adv) & spare[17]);
  wire go = run & ~stall;

  // ---- arithmetic
  wire [15:0] imm = {{9{ins[6] & ins[12:10] == 0}}, ins[6:0]};
  wire [3:0]  op = c_alu ? ins[12:9] :
                   ins[12:10] == 0 ? 4'd0 : ins[12:10] == 1 ? 4'd2 : ins[12:10] == 2 ? 4'd3 : ins[12:10] == 3 ? 4'd4 :
                   ins[12:10] == 4 ? 4'd5 : ins[12:10] == 5 ? 4'd6 : ins[12:10] == 6 ? 4'd7 : 4'd8;
  wire [15:0] y = c_alu ? b : imm;
  wire        minus = op == 1 | op == 7 | op == 8 | op == 9;
  wire [16:0] sum = {1'b0, a} + {1'b0, minus ? ~y : y} + {16'b0, minus};
  wire        lt = op == 9 && a[15] != y[15] ? a[15] : ~sum[16];
  logic [15:0] alu, rev;
  always_comb for (int i = 0; i < 16; i++) rev[i] = a[15 - i];
  always_comb case (op)
    0, 1:    alu = sum[15:0];
    2:       alu = a & y;
    3:       alu = a | y;
    4:       alu = a ^ y;
    5:       alu = a << y[3:0];
    6:       alu = a >> y[3:0];
    7:       alu = {15'b0, sum[15:0] == 0};
    8, 9:    alu = {15'b0, lt};
    10:      alu = {15'b0, ^a};
    11:      alu = rev;
    12:      alu = {1'b0, a[15:1]} ^ (a[0] ? y : 16'b0);
    13:      alu = {a[7:0], a[15:8]};
    14:      alu = a & ~y;
    default: alu = a;
  endcase

  // ---- register write
  wire shift_in = c_shift & ins[12];
  wire obit = ins[11] ? a[15] : a[0];
  wire ibit = in[pin] ^ ins[10];
  logic        we;
  logic [2:0]  wi;
  logic [15:0] wd;
  always_comb begin
    we = 0; wi = ins[2:0]; wd = alu;
    case (cls)
      0: begin
        we = ~ins[6];
        wd = ins[11] ? {a[14:0], shift_in & ibit} : {shift_in & ibit, a[15:1]};
      end
      3: if (sys & (fn == 0 | (fn == 2 & fin_ok))) begin we = 1; wd = fin; end
      4: begin we = 1; wi = ins[8:6]; end
      5: begin we = 1; wi = ins[9:7]; end
      6: begin we = 1; wi = ins[12:10]; wd = {6'b0, ins[9:0]}; end
      7: begin
        wi = ins[9:7];
        if (ins[12:10] == 1) begin we = 1; wd = a - 16'd1; end
        else if (ins[12:10] == 6) begin we = 1; wi = 7; wd = {8'b0, pc + 8'd1}; end
        else if (ext & ~ins[6]) begin we = 1; wd = {ins[5:0], a[9:0]}; end
        else if (xfn) case (ins[5:3])
          1: begin we = 1; wd = {8'b0, bus_in}; end
          3: begin we = 1; wd = el; end
          4: begin we = 1; wd = {14'b0, flag, par}; end
          default: we = 0;
        endcase
      end
      default: we = 0;
    endcase
  end

  // ---- next address
  logic taken;
  always_comb case (ins[12:10])
    0, 6:    taken = 1;
    1:       taken = a != 16'd1;
    2:       taken = a == 0;
    3:       taken = a != 0;
    4:       taken = ~in[ins[9:7]];
    5:       taken = in[ins[9:7]];
    default: taken = xfn & ins[5:3] == 0;
  endcase
  wire long_jump = ins[12:10] == 0 | ins[12:10] == 6;
  wire [7:0] target = ext ? a[7:0] : long_jump ? ins[7:0] : pc + {ins[6], ins[6:0]};
  wire [7:0] next = start ? entry : c_br & taken ? target : pc + 8'd1;
  assign mem_en = start | go;
  assign mem_addr = next;

  // ---- pin writes
  wire set_bit = c_shift ? obit ^ ins[10] : (ins[12] ? (ins[11] ? par : a[0]) : ins[11]) ^ ins[10];
  wire set_val = go & ((c_shift & ~ins[12]) | (c_set & ~ins[6]));
  wire set_drv = go & c_set & ins[6];
  wire side = go & (c_shift | c_set) & ins[8:7] != 0;
  wire side_bit = ins[8] ? ins[7] : ~val[7];
  wire map_pin = go & xfn & ins[5:3] == 5;

  assign fin_pop = go & sys & (fn == 0 | (fn == 2 & fin_ok));
  assign fout_push = go & sys & (fn == 1 | (fn == 3 & fout_ok));
  assign fout = a;
  assign ev_set = {8{go & sys & fn == 5}} & (8'd1 << pin);
  assign ev_clr = {8{go & evw}} & (8'd1 << pin);

  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) begin
      run <= 0; late <= 0; pc <= 0; od <= 0; el <= 0; tick <= 0; waited <= 0; par <= 0; flag <= 0;
      map <= 0; val <= 8'hff; drv <= 0; bus_base <= 0; bus_val <= 8'hff; bus_drv <= 0;
      for (int i = 0; i < 8; i++) r[i] <= 0;
    end else begin
      if (start) begin
        run <= 1; late <= 0; pc <= entry; el <= 0; waited <= 0; par <= 0; flag <= 0;
      end else if (stop | (go & sys & fn == 4)) begin
        run <= 0;
        if (stop) begin drv <= 0; bus_drv <= 0; end
      end else if (run) begin
        waited <= blocked;
        if (el != 16'hffff) el <= el + 16'd1;
        if (go) begin
          pc <= next;
          if (timed | adv) begin
            el <= spare[16] | &spare[15:0] ? 16'hffff : spare[15:0] + {15'b0, timed};
            if (spare[16:0] != 0) late <= 1;
          end
          // The edge happened 3 clocks before this one, and outputs take 1 more to reach the pin.
          if (c_wait & (waited | ins[11]) & ~(timeout & ~level_ok)) el <= 16'd4;
          if ((sys & (fn == 0 | fn == 1 | fn == 6)) & waited) el <= 0;
          if (we) r[wi] <= wd;
          if (c_shift & ~ins[6]) par <= par ^ (ins[12] ? ibit : obit);
          if (c_wait & ins[10]) flag <= ~level_ok;
          if (sys & fn == 2) flag <= fin_ok;
          if (sys & fn == 3) flag <= fout_ok;
          if (sys & fn == 7) par <= ins[3];
          if (c_misc & ins[12] & sub == 1) tick <= {7'b0, ins[8:0]};
          if (c_misc & ins[12] & sub == 2) tick <= a;
          if (xfn & ins[5:3] == 2) bus_val <= a[7:0];
          if (xfn & ins[5:3] == 6) begin bus_base <= a[4:0]; bus_drv <= a[5]; end
        end
        if (set_val) begin val[pin] <= set_bit; drv[pin] <= ~(od[pin] & set_bit); end
        if (set_drv) drv[pin] <= set_bit;
        if (side) begin val[7] <= side_bit; drv[7] <= ~(od[7] & side_bit); end
        if (map_pin) begin map[5*ins[2:0] +: 5] <= a[4:0]; od[ins[2:0]] <= a[5]; drv[ins[2:0]] <= 0; end
      end
    end
endmodule
`default_nettype wire
