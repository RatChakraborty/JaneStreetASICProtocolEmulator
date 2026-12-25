// Behavior of the 256x16 single-port SRAM block that designs instantiate.
module sram_256x16 (input wire clk, input wire rst_n, input wire en, input wire we, input wire [7:0] addr,
                    input wire [15:0] wdata, output reg [15:0] rdata);
  reg [15:0] mem [0:255];
  always @(posedge clk) if (en) begin
    if (we) mem[addr] <= wdata;
    else rdata <= mem[addr];
  end
endmodule
