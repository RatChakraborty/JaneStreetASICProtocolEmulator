// The common host link: SPI mode 0. Decodes frames into memory writes, lane control and FIFO access.
`default_nettype none
module host (
    input  wire         clk, rst_n,
    input  wire         sck_a, cs_a, mosi_a,
    output logic        miso,
    output logic        mem_we,
    output logic [9:0]  mem_addr,
    output logic [15:0] word,          // data for memory, FIFO and start address
    output logic [3:0]  start, stop, push, pop,
    input  wire  [63:0] fout,
    input  wire  [15:0] status_run_late,   // {12'b0, late, ...} see INFO
    input  wire  [3:0]  run,
    input  wire  [11:0] out_count, in_count
);
  logic [2:0] sck, cs;
  logic [1:0] mosi;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) begin sck <= 0; cs <= '1; mosi <= 0; end
    else begin sck <= {sck[1:0], sck_a}; cs <= {cs[1:0], cs_a}; mosi <= {mosi[0], mosi_a}; end
  wire rise = sck[2:1] == 2'b01, fall = sck[2:1] == 2'b10;

  logic [3:0]  cmd, n;
  logic [1:0]  ch;
  logic        valid_ch, head, addressed;
  logic [15:0] sh, tx;
  logic [9:0]  addr;
  wire [15:0] got = {sh[14:0], mosi[1]};
  wire [1:0] c = head ? got[1:0] : ch;
  wire [15:0] status = {run[c], 4'b0, out_count[3*c +: 3], 5'b0, 3'd4 - in_count[3*c +: 3]};
  wire [3:0] one = valid_ch ? 4'd1 << ch : 4'd0;
  // The value being sent stays in the FIFO until its last bit has gone, so the next one is
  // loaded one clock after the pop.
  logic reload;

  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) begin
      cmd <= 0; n <= 0; ch <= 0; valid_ch <= 0; head <= 1; addressed <= 0; sh <= 0; tx <= 0; addr <= 0;
      miso <= 0; mem_we <= 0; mem_addr <= 0; word <= 0; start <= 0; stop <= 0; push <= 0; pop <= 0; reload <= 0;
    end else begin
      mem_we <= 0; start <= 0; stop <= 0; push <= 0; pop <= 0; reload <= |pop;
      if (cs[1]) begin
        n <= 0; head <= 1; addressed <= 0;
      end else begin
        if (rise) begin
          sh <= got;
          n <= n + 4'd1;
          if (head & n == 7) begin
            head <= 0; n <= 0; cmd <= got[7:4]; ch <= got[1:0]; valid_ch <= got[3:2] == 0;
            if (got[7:4] == 3 & got[3:2] == 0) stop <= 4'd1 << got[1:0];
            tx <= got[3:2] != 0 ? 16'b0 : got[7:4] == 5 ? fout[16*c +: 16] :
                  got[7:4] == 6 ? status : got[7:4] == 7 ? status_run_late : 16'b0;
          end else if (~head & n == 15) begin
            word <= got;
            case (cmd)
              1: if (~addressed) begin addressed <= 1; addr <= got[9:0]; end
                 else begin mem_we <= 1; mem_addr <= addr; addr <= addr + 10'd1; end
              2: start <= one;
              4: push <= one;
              5: pop <= one;
              default: ;
            endcase
          end
        end
        if (fall & ~head) begin miso <= tx[15]; tx <= {tx[14:0], 1'b0}; end
        if (reload) tx <= fout[16*ch +: 16];
      end
    end
endmodule
`default_nettype wire
