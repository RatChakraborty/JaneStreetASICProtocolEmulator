`default_nettype none
// The host link of hostlink.py. Bits are counted from the start of a frame: 8 for the command, then words of 16.
module host #(parameter LANES = 1) (
    input  wire clk, rst_n, sck, cs, mosi,
    output reg  miso,
    output reg  [15:0] word,                     // the last word received, valid with the strobes below
    output reg  store,
    output reg  [9:0] addr,
    output reg  [LANES - 1:0] start, stop, push, pop,
    input  wire [16 * LANES - 1:0] head,         // next value of each output FIFO
    input  wire [16 * LANES - 1:0] status
);
  reg [2:0] sck_s, cs_s;
  reg [1:0] mosi_s;
  reg [4:0] bits;                                // bits still to come in this command or word
  reg first, addressed, refill;
  reg [3:0] cmd, ch;
  reg [15:0] out;
  wire up = ~sck_s[2] & sck_s[1] & ~cs_s[1];
  wire down = sck_s[2] & ~sck_s[1] & ~cs_s[1];
  wire [15:0] in = {word[14:0], mosi_s[1]};
  wire [3:0] sel = first ? in[3:0] : ch;
  wire [LANES - 1:0] one = {{(LANES - 1){1'b0}}, 1'b1};
  // one is LANES bits wide, so one << sel is already zero for sel >= LANES.
  wire [LANES - 1:0] lane = one << sel;
  reg [15:0] value, state;
  integer i;
  always @* begin
    value = 16'd0;
    state = 16'd0;
    for (i = 0; i < LANES; i = i + 1)
      if (lane[i]) begin
        value = head[16 * i +: 16];
        state = status[16 * i +: 16];
      end
  end
  always @(posedge clk or negedge rst_n)
    if (!rst_n) begin
      sck_s <= 0; cs_s <= 3'b111; mosi_s <= 0; miso <= 0; word <= 0; store <= 0; addr <= 0;
      start <= 0; stop <= 0; push <= 0; pop <= 0; bits <= 5'd8; first <= 1; addressed <= 0; refill <= 0;
      cmd <= 0; ch <= 0; out <= 0;
    end else begin
      sck_s <= {sck_s[1:0], sck}; cs_s <= {cs_s[1:0], cs}; mosi_s <= {mosi_s[0], mosi};
      start <= 0; stop <= 0; push <= 0; pop <= 0; store <= 0;
      refill <= |pop;
      if (store) addr <= addr + 10'd1;
      if (cs_s[1]) begin
        bits <= 5'd8; first <= 1; addressed <= 0;
      end else if (up) begin
        word <= in;
        bits <= bits - 5'd1;
        if (bits == 5'd1) begin
          bits <= 5'd16;
          first <= 0;
          if (first) begin
            cmd <= in[7:4]; ch <= in[3:0];
            if (in[7:4] == 4'd3) stop <= lane;
            out <= in[7:4] == 4'd5 ? value : in[7:4] == 4'd6 ? state : 16'd0;
          end else case (cmd)
            4'd1: begin
              addressed <= 1;
              if (addressed) store <= 1; else addr <= in[9:0];
            end
            4'd2: start <= lane;
            4'd4: push <= lane;
            4'd5: pop <= lane;
            default: ;
          endcase
        end
      end
      if (down & ~first) begin miso <= out[15]; out <= {out[14:0], 1'b0}; end
      if (refill) out <= value;                  // the clock after the FIFO moved on
    end
endmodule
`default_nettype wire
