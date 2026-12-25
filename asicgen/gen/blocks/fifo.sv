`default_nettype none
// Values move towards slot 0, which is always the next one out.
module fifo #(parameter DEPTH = 4) (
    input  wire clk, rst_n, push, pop,
    input  wire [15:0] d,
    output wire [15:0] q,
    output wire ok, room,
    output reg  [3:0] count
);
  reg [16 * DEPTH - 1:0] data;
  assign q = data[15:0];
  assign ok = count != 4'd0;
  assign room = count != DEPTH;
  wire in = push & room, out = pop & ok;
  wire [3:0] at = count - {3'd0, out};
  integer i;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) begin
      count <= 4'd0;
      data <= 0;
    end else begin
      count <= at + {3'd0, in};
      for (i = 0; i < DEPTH; i = i + 1)
        if (in && at == i) data[16 * i +: 16] <= d;
        else if (out && i + 1 < DEPTH) data[16 * i +: 16] <= data[16 * ((i + 1) % DEPTH) +: 16];
    end
endmodule
`default_nettype wire
