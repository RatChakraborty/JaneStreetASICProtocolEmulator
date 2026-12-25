`timescale 1ns/1ps
// Pins of one design. Driven by cosim.py. Clock edges fall between the times at which pins change.
module bench_tb;
  reg clk = 0, rst_n = 0;
  reg [7:0] ui = 8'h02;
  reg [7:0] peer_en = 0, peer = 0, pull = 8'hff;
  wire [7:0] uo, uio_out, uio_oe;
  wire [7:0] uio_in = (uio_oe & uio_out) | (~uio_oe & ((peer_en & peer) | (~peer_en & pull)));
  reg [15:0] clashes = 0;
  always #8 clk = ~clk;
  always @(posedge clk) if (rst_n && |(uio_oe & peer_en & (uio_out ^ peer))) clashes <= clashes + 1;
  // cosim.py sets this. Without it nothing would ever end the simulation.
  reg attached = 0;
  initial #1000 if (!attached) $finish;
  tt_um_protocol_emulator dut (.clk(clk), .rst_n(rst_n), .ena(1'b1), .ui_in(ui), .uo_out(uo),
                               .uio_in(uio_in), .uio_out(uio_out), .uio_oe(uio_oe));
endmodule
