module sync_fifo (
    input logic clk, input logic rst_n, input logic push, input logic [7:0] wdata,
    input logic pop, output logic [7:0] rdata, output logic full, output logic empty
);
  logic [7:0] mem [0:7];
  logic [3:0] wp, rp;
  assign empty = wp == rp;
  assign full = (wp[2:0] == rp[2:0]) && (wp[3] != rp[3]);
  assign rdata = mem[rp[2:0]];
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      wp <= 4'd0;
      rp <= 4'd0;
    end else begin
      if (push && !full) begin
        mem[wp[2:0]] <= wdata;
        wp <= wp + 4'd1;
      end
      if (pop && !empty) rp <= rp + 4'd1;
    end
  end
endmodule
