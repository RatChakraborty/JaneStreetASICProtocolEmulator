module uart_tx (
    input logic clk, input logic rst_n, input logic start, input logic [7:0] data,
    input logic [7:0] divisor, output logic tx, output logic busy
);
  logic [8:0] sh;
  logic [7:0] cnt;
  logic [3:0] left;
  assign busy = left != 4'd0;
  assign tx = busy ? sh[0] : 1'b1;
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      left <= 4'd0;
      cnt <= 8'd0;
      sh <= 9'd0;
    end else if (!busy) begin
      if (start) begin
        sh <= {data, 1'b0};
        left <= 4'd10;
        cnt <= divisor;
      end
    end else if (cnt == 8'd0) begin
      cnt <= divisor;
      sh <= {1'b1, sh[8:1]};
      left <= left - 4'd1;
    end else cnt <= cnt - 8'd1;
  end
endmodule
