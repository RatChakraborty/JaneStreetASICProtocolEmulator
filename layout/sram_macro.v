// The foundry's 256x16 SRAM with the interface that designs use.
`default_nettype none
module sram_256x16 (input wire clk, input wire rst_n, input wire en, input wire we, input wire [7:0] addr,
                    input wire [15:0] wdata, output wire [15:0] rdata);
  RM_IHPSG13_1P_256x16_c2_bm_bist ram (
      .A_CLK(clk), .A_MEN(en), .A_WEN(we), .A_REN(~we), .A_ADDR(addr), .A_DIN(wdata), .A_DLY(1'b1), .A_DOUT(rdata),
      .A_BM(16'hffff), .A_BIST_CLK(1'b0), .A_BIST_EN(1'b0), .A_BIST_MEN(1'b0), .A_BIST_WEN(1'b0),
      .A_BIST_REN(1'b0), .A_BIST_ADDR(8'd0), .A_BIST_DIN(16'd0), .A_BIST_BM(16'd0));
  wire unused = &{rst_n, 1'b0};
endmodule
`default_nettype wire
