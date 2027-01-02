`default_nettype none
module lane (
    input  wire         clk, rst_n, start, stop,
    input  wire  [7:0]  entry,
    output reg          run,
    output wire         mem_en,
    output wire  [7:0]  mem_addr,
    input  wire  [15:0] ins,
    input  wire  [23:0] pins,
    output reg   [39:0] map,
    output reg   [7:0]  val, drv,
    input  wire  [15:0] fin,
    input  wire         fin_ok, fout_ok,
    output wire         fin_pop, fout_push,
    output reg   [15:0] fout
);
  function [15:0] konst(input [2:0] i); 
    case (i) 
      3'd0: konst = 16'd0; 
      3'd1: konst = 16'd1; 
      3'd2: konst = 16'd40; 
      3'd3: konst = 16'd8; 
      3'd4: konst = 16'd6; 
      3'd5: konst = 16'd24; 
      3'd6: konst = 16'd75; 
      default: konst = 16'd0; 
    endcase 
  endfunction

  reg [7:0] pc;
  reg [2:0] cnt;
  reg [3:0] phase;
  reg       hold;
  reg [15:0] el;
  reg [127:0] r;
  reg [15:0] b0;
  reg [15:0] b1;
  reg [15:0] b2;
  wire [15:0] w0 = cnt == 3'd0 ? ins : b0;
  wire [15:0] w1 = cnt == 3'd1 ? ins : b1;
  wire [15:0] w2 = cnt == 3'd2 ? ins : b2;
  wire [31:0] level_of = {8'hff, pins};

  wire [4:0] op = w0[15:11];
  reg [2:0] total;
  reg [3:0] a0; reg [2:0] ea0; reg [15:0] o0;
  reg [3:0] a1; reg [2:0] ea1; reg [15:0] o1;
  reg [3:0] a2; reg [2:0] ea2; reg [15:0] o2;
  reg [4:0] ka0; reg [2:0] eb0; reg [15:0] k0;
  reg [2:0] p0; wire [4:0] cp0 = map[5 * p0 +: 5]; wire lv0 = level_of[cp0];
  
  always_comb begin
    total = 3'd1;
    a0 = 4'd0; ea0 = 3'd0; a1 = 4'd0; ea1 = 3'd0; a2 = 4'd0; ea2 = 3'd0;
    ka0 = 5'd0; eb0 = 3'd0; p0 = 3'd0;
    case (op)
      5'd4, 5'd5, 5'd6, 5'd7, 5'd8, 5'd9, 5'd10, 5'd11: begin 
        a0 = {1'b0, w0[10:8]}; a1 = w0[7:4]; a2 = w0[3:0]; total = 3'd1; 
        if (w0[7:4] == 4'd15) begin ea1 = total; total = total + 3'd1; end 
        if (w0[3:0] == 4'd15) begin ea2 = total; total = total + 3'd1; end 
      end
      5'd12: begin a0 = {1'b0, w0[10:8]}; p0 = w0[7:5]; total = 3'd1; end
      5'd13: begin a0 = {1'b0, w0[10:8]}; a1 = w0[7:4]; total = 3'd1; if (w0[7:4] == 4'd15) begin ea1 = total; total = total + 3'd1; end end
      5'd14, 5'd15: begin p0 = w0[10:8]; a0 = w0[7:4]; total = 3'd1; if (w0[7:4] == 4'd15) begin ea0 = total; total = total + 3'd1; end end
      5'd16, 5'd19: begin a0 = w0[10:7]; total = 3'd1; if (w0[10:7] == 4'd15) begin ea0 = total; total = total + 3'd1; end end
      5'd17, 5'd30: begin p0 = w0[10:8]; ka0 = w0[7:3]; total = 3'd1; if (w0[7:3] == 5'd31) begin eb0 = total; total = total + 3'd1; end end
      5'd18: begin a0 = {1'b0, w0[10:8]}; total = 3'd1; end
      5'd20: begin p0 = w0[10:8]; a0 = {1'b0, w0[7:5]}; total = 3'd1; end
      5'd21: begin p0 = w0[10:8]; a0 = {1'b0, w0[7:5]}; ka0 = w0[4:0]; total = 3'd1; if (w0[4:0] == 5'd31) begin eb0 = total; total = total + 3'd1; end end
      5'd22, 5'd23: begin p0 = w0[10:8]; a0 = {1'b0, w0[7:5]}; a1 = w0[4:1]; total = 3'd1; if (w0[4:1] == 4'd15) begin ea1 = total; total = total + 3'd1; end end
      5'd24: begin p0 = w0[10:8]; a0 = {1'b0, w0[7:5]}; ka0 = w0[4:0]; total = 3'd1; if (w0[4:0] == 5'd31) begin eb0 = total; total = total + 3'd1; end end
      5'd25: begin a0 = {1'b0, w0[10:8]}; p0 = w0[7:5]; ka0 = w0[4:0]; total = 3'd1; if (w0[4:0] == 5'd31) begin eb0 = total; total = total + 3'd1; end end
      5'd26: begin a0 = {1'b0, w0[10:8]}; p0 = w0[7:5]; total = 3'd1; end
      5'd27: begin p0 = w0[10:8]; a0 = w0[7:4]; a1 = w0[3:0]; total = 3'd1; if (w0[7:4] == 4'd15) begin ea0 = total; total = total + 3'd1; end if (w0[3:0] == 4'd15) begin ea1 = total; total = total + 3'd1; end end
      5'd28, 5'd29: begin a0 = w0[10:7]; p0 = w0[6:4]; a1 = w0[3:0]; total = 3'd1; if (w0[10:7] == 4'd15) begin ea0 = total; total = total + 3'd1; end if (w0[3:0] == 4'd15) begin ea1 = total; total = total + 3'd1; end end
      5'd31: begin p0 = w0[10:8]; a0 = w0[7:4]; a1 = {1'b0, w0[3:1]}; total = 3'd1; if (w0[7:4] == 4'd15) begin ea0 = total; total = total + 3'd1; end end
      5'd1, 5'd2: a0 = {1'b0, w0[10:8]};
      5'd3: begin a0 = w0[10:7]; if (w0[10:7] == 4'd15) begin ea0 = total; total = total + 3'd1; end end
      default: ;
    endcase
  end
  
  // Replace lit array with compact selector
  function [15:0] sel_lit(input [2:0] idx);
    case (idx)
      3'd0: sel_lit = w0;
      3'd1: sel_lit = w1;
      3'd2: sel_lit = w2;
      default: sel_lit = 16'd0;
    endcase
  endfunction
  
  always_comb begin
    o0 = !a0[3] ? r[16 * a0[2:0] +: 16] : a0[2:0] == 3'd7 ? sel_lit(ea0) : konst(a0[2:0]); 
    o1 = !a1[3] ? r[16 * a1[2:0] +: 16] : a1[2:0] == 3'd7 ? sel_lit(ea1) : konst(a1[2:0]); 
    o2 = !a2[3] ? r[16 * a2[2:0] +: 16] : a2[2:0] == 3'd7 ? sel_lit(ea2) : konst(a2[2:0]);
    k0 = ka0 == 5'd31 ? sel_lit(eb0) : {11'd0, ka0};
  end

  reg [15:0] v0;
  reg [15:0] v1;
  reg [15:0] v2;
  reg [2:0] wa0; 
  reg [15:0] wd0;
  reg [0:0] we;
  reg [15:0] t, n;
  reg [7:0] nval, ndrv;
  reg [3:0] nphase;
  reg need_in, need_out, is_adv, is_wait, level, last, jump, halt, setmap, rep;
  
  always_comb begin
    v0 = o0; v1 = o1; v2 = o2;
    wa0 = 3'd0; wd0 = 16'd0;
    we = 0; t = 16'd0; n = 16'd0; nval = val; ndrv = drv; nphase = 4'd0; 
    fout = 16'd0;
    need_in = 0; need_out = 0; is_adv = 0; is_wait = 0; level = 0; last = 0; jump = 0; halt = 0; setmap = 0; rep = 0;
    case (op)
      5'd4, 5'd5: begin 
        if (!hold) begin 
          v0 = (op == 5'd4) ? (v1 + v2) : (v1 - v2); 
          we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; 
        end 
        last = 1'b1; 
      end
      5'd6: begin if (!hold) begin v0 = (v1 & v2); we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end last = 1'b1; end
      5'd7: begin if (!hold) begin v0 = (v1 | v2); we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end last = 1'b1; end
      5'd8: begin if (!hold) begin v0 = (v1 ^ v2); we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end last = 1'b1; end
      5'd9: begin if (!hold) begin v0 = (v1 << v2[3:0]); we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end last = 1'b1; end
      5'd10: begin if (!hold) begin v0 = (v1 >> v2[3:0]); we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end last = 1'b1; end
      5'd11: begin if (!hold) begin v0 = {15'd0, v1 == v2}; we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end last = 1'b1; end
      5'd12: begin if (!hold) begin v0 = {15'd0, lv0}; we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end last = 1'b1; end
      5'd13: begin if (!hold) begin v0 = v1; we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end last = 1'b1; end
      5'd14: begin if (!hold) begin t = v0; nval[p0] = t[0]; ndrv[p0] = 1'b1;  end last = 1'b1; end
      5'd15: begin if (!hold) begin t = v0; nval[p0] = 1'b0; ndrv[p0] = t[0];  end last = 1'b1; end
      5'd16: begin is_adv = 1'b1; n = v0; last = 1'b1; end
      5'd17: begin is_wait = 1'b1; t = k0; level = lv0 == t[0]; last = 1'b1; end
      5'd18: begin need_in = 1'b1; if (!hold) begin v0 = fin; we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end last = 1'b1; end
      5'd19: begin need_out = 1'b1; if (!hold) begin fout = v0;  end last = 1'b1; end
      5'd20: begin if (!hold) begin t = (v0 >> 16'd7); nval[p0] = t[0]; ndrv[p0] = 1'b1; v0 = (v0 << 16'd1); we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end last = 1'b1; end
      5'd21: begin if (!hold) begin t = (v0 >> 16'd7); nval[p0] = t[0]; ndrv[p0] = 1'b1; v0 = (v0 << 16'd1); we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end is_adv = 1'b1; n = k0; last = 1'b1; end
      5'd22: begin if (!hold) begin t = (v0 & 16'd1); nval[p0] = t[0]; ndrv[p0] = 1'b1; v0 = (v0 >> 16'd1); we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end is_adv = 1'b1; n = v1; last = 1'b1; end
      5'd23: begin if (!hold) begin t = ((v0 >> 16'd7) ^ 16'd1); nval[p0] = 1'b0; ndrv[p0] = t[0]; v0 = (v0 << 16'd1); we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end is_adv = 1'b1; n = v1; last = 1'b1; end
      5'd24: case (phase) 4'd0: begin if (!hold) begin t = ((v0 & 16'd1) ^ 16'd1); nval[p0] = t[0]; ndrv[p0] = 1'b1;  end is_adv = 1'b1; n = k0; nphase = 4'd1; end 4'd1: begin if (!hold) begin t = (v0 & 16'd1); nval[p0] = t[0]; ndrv[p0] = 1'b1; v0 = (v0 >> 16'd1); we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end is_adv = 1'b1; n = k0; last = 1'b1; end default: last = 1'b1; endcase
      5'd25: begin if (!hold) begin v0 = (({15'd0, lv0} << 16'd7) | (v0 >> k0[3:0])); we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end last = 1'b1; end
      5'd26: begin if (!hold) begin v0 = ({15'd0, lv0} | (v0 << 16'd1)); we[0] = 1'b1; wa0 = a0[2:0]; wd0 = v0; end last = 1'b1; end
      5'd27: begin if (!hold) begin t = v0; nval[p0] = t[0]; ndrv[p0] = 1'b1;  end is_adv = 1'b1; n = v1; last = 1'b1; end
      5'd28: case (phase) 4'd0: begin is_adv = 1'b1; n = v0; nphase = 4'd1; end 4'd1: begin if (!hold) begin t = v1; nval[p0] = 1'b0; ndrv[p0] = t[0];  end last = 1'b1; end default: last = 1'b1; endcase
      5'd29: case (phase) 4'd0: begin is_adv = 1'b1; n = v0; nphase = 4'd1; end 4'd1: begin if (!hold) begin t = v1; nval[p0] = t[0]; ndrv[p0] = 1'b1;  end last = 1'b1; end default: last = 1'b1; endcase
      5'd30: case (phase) 4'd0: begin if (!hold) begin t = 16'd0; nval[p0] = 1'b0; ndrv[p0] = t[0];  end is_wait = 1'b1; t = k0; level = lv0 == t[0]; nphase = 4'd1; end 4'd1: begin is_adv = 1'b1; n = 16'd75; nphase = 4'd2; end 4'd2: begin if (!hold) begin t = 16'd1; nval[p0] = 1'b0; ndrv[p0] = t[0];  end last = 1'b1; end default: last = 1'b1; endcase
      5'd31: begin if (!hold) begin t = v0; nval[p0] = t[0]; ndrv[p0] = 1'b1; v1 = (w0[0] ? (v1 - 16'd1) : (v1 >> 16'd1)); we[0] = 1'b1; wa0 = a1[2:0]; wd0 = v1; end last = 1'b1; end
      5'd0: begin last = 1'b1; jump = w0[10:9] == 2'd0; halt = w0[10:9] == 2'd1; setmap = w0[10:9] == 2'd2; end
      5'd1: begin last = 1'b1; wa0 = a0[2:0]; wd0 = v0 - 16'd1; we[0] = 1'b1; jump = v0 != 16'd1; end
      5'd2: begin last = 1'b1; jump = v0 == 16'd0; end
      5'd3: begin last = 1'b1; rep = 1'b1; end
      default: last = 1'b1;
    endcase
  end

  wire ready = run & cnt + 3'd1 == total;
  wire starve = ready & ~hold & need_in & ~fin_ok;
  wire fire = ready & ~hold & ~starve & ~(need_out & ~fout_ok);
  assign fin_pop = fire & need_in;
  assign fout_push = fire & need_out;
  wire [16:0] left = {1'b0, el} - {1'b0, n};
  wire done = (fire | ready & hold) & (is_adv ? ~left[16] : is_wait ? level : 1'b1);
  wire finish = done & last;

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
      run <= 0; pc <= 0; cnt <= 0; phase <= 0; hold <= 0; el <= 0; r <= 0; map <= 0; val <= 0; drv <= 0;
      s0 <= 0; e0 <= 0; n0 <= 0; s1 <= 0; e1 <= 0; n1 <= 0; act <= 0;
      b0 <= 0; b1 <= 0; b2 <= 0;
    end else if (stop | start) begin
      run <= start; pc <= entry; cnt <= 0; phase <= 0; hold <= 0; el <= 0; act <= 0;
      if (stop) drv <= 0;
    end else if (run) begin
      el <= starve ? 16'd0 : done & is_adv ? left[15:0] + 16'd1 : done & is_wait ? 16'd1 : &el ? el : el + 16'd1;
      hold <= ready & (hold | fire) & ~done;
      if (move) pc <= mem_addr;
      if (!ready) begin
        cnt <= cnt + 3'd1;
        case (cnt) 3'd0: b0 <= ins; 3'd1: b1 <= ins; 3'd2: b2 <= ins; default: ; endcase
      end
      if (fire) begin
        val <= nval; drv <= ndrv;
        if (we[0]) r[16 * wa0 +: 16] <= wd0;
        if (setmap) map[5 * w0[7:5] +: 5] <= w0[4:0];
      end
      if (done) begin
        phase <= last ? 4'd0 : nphase;
      end
      if (finish) begin
        cnt <= 0;
        if (halt) run <= 0;
        if (at1 & n1 != 8'd0) begin n1 <= n1 - 8'd1; if (n1 == 8'd1) act[1] <= 0; end
        if (at0 & n0 != 8'd0) begin n0 <= n0 - 8'd1; if (n0 == 8'd1) act[0] <= 0; end
        if (rep & ~act[0]) begin act[0] <= 1; s0 <= inc; e0 <= pc + {1'b0, w0[6:0]}; n0 <= v0[7:0]; end
        if (rep & act[0]) begin act[1] <= 1; s1 <= inc; e1 <= pc + {1'b0, w0[6:0]}; n1 <= v0[7:0]; end
      end
    end
endmodule
`default_nettype wire
