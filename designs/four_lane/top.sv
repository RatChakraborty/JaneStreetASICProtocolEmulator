// Four lanes, their program memories and FIFOs, the pin fabric and the host link.
// Chip pins are numbered 0-7 uio, 8-15 uo (8 is the host's MISO) and 16-23 ui (16-18 are the host's).
`default_nettype none
module tt_um_protocol_emulator (
    input wire clk, input wire rst_n, input wire ena,
    input wire [7:0] ui_in, output wire [7:0] uo_out,
    input wire [7:0] uio_in, output wire [7:0] uio_out, output wire [7:0] uio_oe
);
  // Reset is released in step with the clock.
  logic [1:0] rs;
  always_ff @(posedge clk or negedge rst_n) if (!rst_n) rs <= 0; else rs <= {rs[0], 1'b1};
  wire rst = rs[1];

  logic [15:0] pad, level;           // registered drive enable and level of pins 0-15
  logic [23:0] s1, s2;
  always_ff @(posedge clk) begin
    s1 <= {ui_in, level[15:8], uio_in};
    s2 <= s1;
  end

  wire miso, mem_we;
  wire [9:0] host_addr;
  wire [15:0] word;
  wire [3:0] start, stop, push, pop, run, late;
  wire [63:0] fout;
  wire [11:0] out_count, in_count;
  host u_host (.clk(clk), .rst_n(rst), .sck_a(ui_in[0]), .cs_a(ui_in[1]), .mosi_a(ui_in[2]), .miso(miso),
               .mem_we(mem_we), .mem_addr(host_addr), .word(word), .start(start), .stop(stop), .push(push),
               .pop(pop), .fout(fout), .status_run_late({12'b0, late}), .run(run), .out_count(out_count),
               .in_count(in_count));

  logic [7:0] events;
  wire [31:0] ev_set, ev_clr;
  wire [159:0] map;
  wire [31:0] val, drv, bus_val;
  wire [19:0] bus_base;
  wire [3:0] bus_drv;
  always_ff @(posedge clk or negedge rst)
    if (!rst) events <= 0;
    else events <= (events & ~(ev_clr[7:0] | ev_clr[15:8] | ev_clr[23:16] | ev_clr[31:24]))
                   | ev_set[7:0] | ev_set[15:8] | ev_set[23:16] | ev_set[31:24];

  // Named one by one, because the layout refers to these instances.
  wire [3:0] mem_en, mem_wr;
  wire [31:0] mem_addr;
  wire [63:0] mem_q;
  sram_256x16 mem0 (.clk(clk), .rst_n(rst), .en(mem_en[0]), .we(mem_wr[0]), .addr(mem_addr[7:0]), .wdata(word),
                    .rdata(mem_q[15:0]));
  sram_256x16 mem1 (.clk(clk), .rst_n(rst), .en(mem_en[1]), .we(mem_wr[1]), .addr(mem_addr[15:8]), .wdata(word),
                    .rdata(mem_q[31:16]));
  sram_256x16 mem2 (.clk(clk), .rst_n(rst), .en(mem_en[2]), .we(mem_wr[2]), .addr(mem_addr[23:16]), .wdata(word),
                    .rdata(mem_q[47:32]));
  sram_256x16 mem3 (.clk(clk), .rst_n(rst), .en(mem_en[3]), .we(mem_wr[3]), .addr(mem_addr[31:24]), .wdata(word),
                    .rdata(mem_q[63:48]));

  for (genvar k = 0; k < 4; k++) begin : g
    wire men, fpop, fpush, iok, ofree;
    wire [7:0] maddr;
    wire [15:0] ins, fi, fo;
    wire hit = mem_we & host_addr[9:8] == k & ~run[k];
    assign mem_en[k] = hit | men, mem_wr[k] = hit, mem_addr[8*k +: 8] = hit ? host_addr[7:0] : maddr;
    assign ins = mem_q[16*k +: 16];
    fifo u_in (.clk(clk), .rst_n(rst), .clear(stop[k]), .push(push[k]), .pop(fpop), .d(word), .q(fi), .ok(iok),
               .free(), .count(in_count[3*k +: 3]));
    fifo u_out (.clk(clk), .rst_n(rst), .clear(stop[k]), .push(fpush), .pop(pop[k]), .d(fo), .q(fout[16*k +: 16]),
                .ok(), .free(ofree), .count(out_count[3*k +: 3]));
    lane u_lane (.clk(clk), .rst_n(rst), .start(start[k]), .stop(stop[k]), .entry(word[7:0]), .run(run[k]),
                 .late(late[k]), .mem_en(men), .mem_addr(maddr), .ins(ins), .pins(s2), .map(map[40*k +: 40]),
                 .val(val[8*k +: 8]), .drv(drv[8*k +: 8]), .bus_base(bus_base[5*k +: 5]),
                 .bus_val(bus_val[8*k +: 8]), .bus_drv(bus_drv[k]), .fin(fi), .fin_ok(iok), .fout_ok(ofree),
                 .fin_pop(fpop), .fout_push(fpush), .fout(fo), .events(events), .ev_set(ev_set[8*k +: 8]),
                 .ev_clr(ev_clr[8*k +: 8]));
  end

  // A pin is driven if any lane drives it, and low wins, so lanes can share an open-drain wire.
  logic [15:0] any, low;
  always_comb begin
    any = 0; low = 0;
    for (int k = 0; k < 4; k++) begin
      for (int i = 0; i < 8; i++)
        for (int p = 0; p < 16; p++) begin
          if (drv[8*k + i] & map[40*k + 5*i +: 5] == 5'(p)) begin any[p] = 1; low[p] = low[p] | ~val[8*k + i]; end
          if (bus_drv[k] & bus_base[5*k +: 5] + 5'(i) == 5'(p)) begin any[p] = 1; low[p] = low[p] | ~bus_val[8*k + i]; end
        end
    end
  end
  always_ff @(posedge clk or negedge rst)
    if (!rst) begin pad <= 0; level <= 16'hffff; end
    else begin pad <= any; level <= ~low; end
  assign uio_out = level[7:0];
  assign uio_oe = pad[7:0];
  assign uo_out = {level[15:9], miso};
  wire unused = &{ena, pad[15:8], level[8], 1'b0};
endmodule
`default_nettype wire
