`default_nettype none
module tt_um_protocol_emulator (
    input  wire [7:0] ui_in, output wire [7:0] uo_out,
    input  wire [7:0] uio_in, output wire [7:0] uio_out, output wire [7:0] uio_oe,
    input  wire ena, input wire clk, input wire rst_n
);
  // reset ends on a clock edge
  reg [1:0] rs;
  always @(posedge clk or negedge rst_n) if (!rst_n) rs <= 0; else rs <= {rs[0], 1'b1};
  wire rst = rs[1];
  reg [23:0] meta, level;
  always @(posedge clk or negedge rst) if (!rst) begin meta <= 0; level <= 0; end
    else begin meta <= {uio_in, uo_out, ui_in}; level <= meta; end

  wire miso, store; wire [9:0] addr; wire [15:0] word; wire [3:0] start, stop, hpush, hpop;
  wire [63:0] head, status;
  host #(.LANES(4)) host (.clk(clk), .rst_n(rst), .sck(ui_in[0]), .cs(ui_in[1]), .mosi(ui_in[2]), .miso(miso),
      .word(word), .store(store), .addr(addr), .start(start), .stop(stop), .push(hpush), .pop(hpop), .head(head),
      .status(status));
  wire [159:0] map; wire [31:0] val, drv;

  wire [15:0] ins0, fi0, fo0; wire [7:0] ma0; wire me0, ok0, room0, pop0, push0, run0;
  wire [3:0] ic0, oc0;
  wire hw0 = store & addr[9:8] == 2'd0;
  sram_256x16 mem0 (.clk(clk), .rst_n(rst), .en(me0 | hw0), .we(hw0), .addr(hw0 ? addr[7:0] : ma0),
                      .wdata(word), .rdata(ins0));
  lane lane0 (.clk(clk), .rst_n(rst), .start(start[0]), .stop(stop[0]), .entry(word[7:0]), .run(run0),
      .mem_en(me0), .mem_addr(ma0), .ins(ins0), .pins(level), .map(map[0 +: 40]),
      .val(val[0 +: 8]), .drv(drv[0 +: 8]), .fin(fi0), .fin_ok(ok0), .fout_ok(room0),
      .fin_pop(pop0), .fout_push(push0), .fout(fo0));
  fifo #(.DEPTH(4)) in0 (.clk(clk), .rst_n(rst), .push(hpush[0]), .pop(pop0), .d(word), .q(fi0), .ok(ok0),
      .room(), .count(ic0));
  fifo #(.DEPTH(4)) out0 (.clk(clk), .rst_n(rst), .push(push0), .pop(hpop[0]), .d(fo0), .q(head[0 +: 16]),
      .ok(), .room(room0), .count(oc0));
  assign status[0 +: 16] = {run0, 3'd0, oc0, 4'd0, 4'd4 - ic0};

  wire [15:0] ins1, fi1, fo1; wire [7:0] ma1; wire me1, ok1, room1, pop1, push1, run1;
  wire [3:0] ic1, oc1;
  wire hw1 = store & addr[9:8] == 2'd1;
  sram_256x16 mem1 (.clk(clk), .rst_n(rst), .en(me1 | hw1), .we(hw1), .addr(hw1 ? addr[7:0] : ma1),
                      .wdata(word), .rdata(ins1));
  lane lane1 (.clk(clk), .rst_n(rst), .start(start[1]), .stop(stop[1]), .entry(word[7:0]), .run(run1),
      .mem_en(me1), .mem_addr(ma1), .ins(ins1), .pins(level), .map(map[40 +: 40]),
      .val(val[8 +: 8]), .drv(drv[8 +: 8]), .fin(fi1), .fin_ok(ok1), .fout_ok(room1),
      .fin_pop(pop1), .fout_push(push1), .fout(fo1));
  fifo #(.DEPTH(4)) in1 (.clk(clk), .rst_n(rst), .push(hpush[1]), .pop(pop1), .d(word), .q(fi1), .ok(ok1),
      .room(), .count(ic1));
  fifo #(.DEPTH(4)) out1 (.clk(clk), .rst_n(rst), .push(push1), .pop(hpop[1]), .d(fo1), .q(head[16 +: 16]),
      .ok(), .room(room1), .count(oc1));
  assign status[16 +: 16] = {run1, 3'd0, oc1, 4'd0, 4'd4 - ic1};

  wire [15:0] ins2, fi2, fo2; wire [7:0] ma2; wire me2, ok2, room2, pop2, push2, run2;
  wire [3:0] ic2, oc2;
  wire hw2 = store & addr[9:8] == 2'd2;
  sram_256x16 mem2 (.clk(clk), .rst_n(rst), .en(me2 | hw2), .we(hw2), .addr(hw2 ? addr[7:0] : ma2),
                      .wdata(word), .rdata(ins2));
  lane lane2 (.clk(clk), .rst_n(rst), .start(start[2]), .stop(stop[2]), .entry(word[7:0]), .run(run2),
      .mem_en(me2), .mem_addr(ma2), .ins(ins2), .pins(level), .map(map[80 +: 40]),
      .val(val[16 +: 8]), .drv(drv[16 +: 8]), .fin(fi2), .fin_ok(ok2), .fout_ok(room2),
      .fin_pop(pop2), .fout_push(push2), .fout(fo2));
  fifo #(.DEPTH(4)) in2 (.clk(clk), .rst_n(rst), .push(hpush[2]), .pop(pop2), .d(word), .q(fi2), .ok(ok2),
      .room(), .count(ic2));
  fifo #(.DEPTH(4)) out2 (.clk(clk), .rst_n(rst), .push(push2), .pop(hpop[2]), .d(fo2), .q(head[32 +: 16]),
      .ok(), .room(room2), .count(oc2));
  assign status[32 +: 16] = {run2, 3'd0, oc2, 4'd0, 4'd4 - ic2};

  wire [15:0] ins3, fi3, fo3; wire [7:0] ma3; wire me3, ok3, room3, pop3, push3, run3;
  wire [3:0] ic3, oc3;
  wire hw3 = store & addr[9:8] == 2'd3;
  sram_256x16 mem3 (.clk(clk), .rst_n(rst), .en(me3 | hw3), .we(hw3), .addr(hw3 ? addr[7:0] : ma3),
                      .wdata(word), .rdata(ins3));
  lane lane3 (.clk(clk), .rst_n(rst), .start(start[3]), .stop(stop[3]), .entry(word[7:0]), .run(run3),
      .mem_en(me3), .mem_addr(ma3), .ins(ins3), .pins(level), .map(map[120 +: 40]),
      .val(val[24 +: 8]), .drv(drv[24 +: 8]), .fin(fi3), .fin_ok(ok3), .fout_ok(room3),
      .fin_pop(pop3), .fout_push(push3), .fout(fo3));
  fifo #(.DEPTH(4)) in3 (.clk(clk), .rst_n(rst), .push(hpush[3]), .pop(pop3), .d(word), .q(fi3), .ok(ok3),
      .room(), .count(ic3));
  fifo #(.DEPTH(4)) out3 (.clk(clk), .rst_n(rst), .push(push3), .pop(hpop[3]), .d(fo3), .q(head[48 +: 16]),
      .ok(), .room(room3), .count(oc3));
  assign status[48 +: 16] = {run3, 3'd0, oc3, 4'd0, 4'd4 - ic3};

  // Pin switch: compute each pin in parallel from lane hits instead of using a
  // variable-index write.  This removes the dynamic decoder and the <24 guard.
  reg [23:0] on, low;
  integer i, p;
  always @* begin
    on = 24'd0;
    low = 24'd0;
    for (p = 0; p < 24; p = p + 1) begin
      for (i = 0; i < 32; i = i + 1) begin
        if (drv[i] && map[5 * i +: 5] == p) begin
          on[p] = 1'b1;
          if (!val[i]) low[p] = 1'b1;
        end
      end
    end
  end
  assign uo_out = {~low[15:9], miso};
  assign uio_out = ~low[23:16];
  assign uio_oe = on[23:16];
  wire unused = &{ena, on[15:0], low[8:0], 1'b0};
endmodule
`default_nettype wire
