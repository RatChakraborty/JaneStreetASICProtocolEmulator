`default_nettype none
module fifo #(parameter W = 16, parameter A = 2) (
    input wire clk, rst_n, clear, push, pop,
    input wire [W-1:0] d,
    output wire [W-1:0] q,
    output wire ok, free,            // holds a value, has room
    output logic [A:0] count
);
  logic [W-1:0] mem [1 << A];
  logic [A-1:0] rd, wr;
  assign q = mem[rd];
  assign ok = count != 0;
  assign free = ~count[A];
  wire pu = push & free, po = pop & ok;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) begin
      rd <= 0; wr <= 0; count <= 0;
      for (int i = 0; i < (1 << A); i++) mem[i] <= 0;
    end else if (clear) begin rd <= 0; wr <= 0; count <= 0; end
    else begin
      if (pu) begin mem[wr] <= d; wr <= wr + 1'b1; end
      if (po) rd <= rd + 1'b1;
      count <= count + (A+1)'(pu) - (A+1)'(po);
    end
endmodule
`default_nettype wire
