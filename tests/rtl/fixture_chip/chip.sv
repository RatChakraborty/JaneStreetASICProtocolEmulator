// A fixed-function UART behind the host link. It exists to test the evaluator, not as a design:
// it "runs" only if word 0 of its program is 16'hBEEF, and cannot be programmed further.
module tt_um_protocol_emulator (
    input wire clk, input wire rst_n, input wire ena, input wire [7:0] ui_in, output wire [7:0] uo_out,
    input wire [7:0] uio_in, output wire [7:0] uio_out, output wire [7:0] uio_oe);
  // host link
  logic [2:0] sck, cs, si;
  always_ff @(posedge clk) begin
    sck <= {sck[1:0], ui_in[0]}; cs <= {cs[1:0], ui_in[1]}; si <= {si[1:0], ui_in[2]};
  end
  wire rise = sck[2:1] == 2'b01, fall = sck[2:1] == 2'b10;
  logic [7:0] cmd; logic [4:0] n; logic head, addressed; logic [15:0] sh, tx, addr;
  wire [15:0] word = {sh[14:0], si[1]};
  logic run, miso; logic [15:0] key;
  logic [15:0] fi [4], fo [4]; logic [2:0] fic, foc; logic [1:0] fir, fiw, foar, fow;
  logic pull, push; logic [15:0] pushv;
  wire word_done = rise && !head && n == 15;
  wire hpush = word_done && cmd == 8'h40, hpop = word_done && cmd == 8'h51;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) begin
      cmd <= 0; n <= 0; head <= 1; addressed <= 0; sh <= 0; tx <= 0; addr <= 0; run <= 0; miso <= 0; key <= 0;
      fic <= 0; foc <= 0; fir <= 0; fiw <= 0; foar <= 0; fow <= 0;
      for (int i = 0; i < 4; i++) begin fi[i] <= 0; fo[i] <= 0; end
    end else begin
      if (cs[1]) begin n <= 0; head <= 1; addressed <= 0; end
      else begin
        if (rise) begin
          sh <= word; n <= n + 1;
          if (head && n == 7) begin
            head <= 0; n <= 0; cmd <= word[7:0];
            tx <= word[7:4] == 5 ? fo[foar] : {run, 3'b0, 1'b0, word[0] ? foc : 3'd0, 4'b0, 1'b0, 3'd4 - fic};
          end
          if (!head && n == 15) begin
            n <= 0;
            if (cmd[7:4] == 5) tx <= fo[foar + 2'd1];
            if (cmd[7:4] == 1) begin
              addressed <= 1;
              if (!addressed) addr <= word;
              else begin if (addr == 0) key <= word; addr <= addr + 1; end
            end
            if (cmd[7:4] == 2) run <= key == 16'hBEEF;
          end
        end
        if (fall && !head) begin miso <= tx[15]; tx <= {tx[14:0], 1'b0}; end
      end
      if (hpush) begin fi[fiw] <= word; fiw <= fiw + 1; end
      if (pull) fir <= fir + 1;
      fic <= fic + 3'(hpush) - 3'(pull);
      if (push) begin fo[fow] <= pushv; fow <= fow + 1; end
      if (hpop) foar <= foar + 1;
      foc <= foc + 3'(push) - 3'(hpop);
    end
  // transmitter
  logic [10:0] ts; logic [3:0] tb; logic [5:0] tc;
  assign pull = run && tb == 0 && fic != 0;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) begin ts <= '1; tb <= 0; tc <= 0; end
    else if (pull) begin ts <= {1'b1, ^fi[fir][7:0], fi[fir][7:0], 1'b0}; tb <= 11; tc <= 59; end
    else if (tb != 0) begin
      if (tc == 0) begin ts <= {1'b1, ts[10:1]}; tb <= tb - 1; tc <= 59; end else tc <= tc - 1;
    end
  // receiver
  logic [1:0] rs; logic [3:0] rb; logic [6:0] rc; logic [8:0] rd;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) begin rs <= '1; rb <= 0; rc <= 0; rd <= 0; push <= 0; pushv <= 0; end
    else begin
      rs <= {rs[0], uio_in[3]}; push <= 0;
      if (rb == 0) begin if (run && !rs[1]) begin rb <= 10; rc <= 88; end end
      else if (rc != 0) rc <= rc - 1;
      else begin
        rc <= 59; rb <= rb - 1; rd <= {rs[1], rd[8:1]};
        if (rb == 1) begin push <= 1; pushv <= {7'b0, ^rd, rd[7:0]}; end
      end
    end
  assign uo_out = {5'b0, ts[0], 1'b0, miso};
  assign uio_out = 0;
  assign uio_oe = 0;
endmodule
