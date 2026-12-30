`default_nettype none
// The two queues of a lane, 128 values each, in one memory with one port. The lane and the host see small queues that answer at once,
// and values move between those and the memory in clocks when it is free. STOP empties the queue to the lane, START the one from it.
module deep (
    input  wire clk, rst_n, start, stop,
    input  wire hpush, hpop,                     // from the host link
    input  wire [15:0] d,
    output wire [15:0] head,                     // the next value for the host
    output wire [3:0] waiting, free,             // counts for the host, limited to 15
    input  wire pop, push,                       // from the lane
    input  wire [15:0] fout,
    output wire [15:0] fin,
    output wire fin_ok, fout_ok
);
  reg in_n, out_n;                               // resets of the two queues, from flops so that they have no glitches
  always @(posedge clk or negedge rst_n)
    if (!rst_n) begin in_n <= 0; out_n <= 0; end else begin in_n <= ~stop; out_n <= ~start; end

  reg [15:0] skid;                               // a value from the host on its way to the memory
  reg held;
  reg [6:0] iw, ir, ow, or_;
  reg [7:0] in, out;                             // values in the memory
  reg got_in, got_out;                           // the memory delivers a value for the lane or for the host
  wire [3:0] near, ready;
  wire [15:0] rdata, sent;
  wire sent_ok;

  // One access per clock, in this order. A value for the host comes seldom, so nothing waits long.
  wire put_in = held & ~in[7];
  wire get_out = ~put_in & (out != 8'd0) & (ready + {3'd0, got_out} < 4'd2);
  wire get_in = ~put_in & ~get_out & (in != 8'd0) & (near + {3'd0, got_in} < 4'd4);
  wire put_out = ~put_in & ~get_out & ~get_in & sent_ok & ~out[7];
  sram_256x16 mem (.clk(clk), .rst_n(rst_n), .en(put_in | get_out | get_in | put_out), .we(put_in | put_out),
      .addr(put_in ? {1'b0, iw} : get_in ? {1'b0, ir} : get_out ? {1'b1, or_} : {1'b1, ow}),
      .wdata(put_in ? skid : sent), .rdata(rdata));

  fifo #(.DEPTH(4)) to_lane (.clk(clk), .rst_n(in_n), .push(got_in), .pop(pop), .d(rdata), .q(fin), .ok(fin_ok), .room(), .count(near));
  fifo #(.DEPTH(4)) from_lane (.clk(clk), .rst_n(out_n), .push(push), .pop(put_out), .d(fout), .q(sent), .ok(sent_ok), .room(fout_ok), .count());
  fifo #(.DEPTH(2)) to_host (.clk(clk), .rst_n(out_n), .push(got_out), .pop(hpop), .d(rdata), .q(head), .ok(), .room(), .count(ready));

  wire [7:0] left = 8'd128 - in - {7'd0, held};
  wire [7:0] there = out + {4'd0, ready} + {7'd0, got_out};
  assign free = |left[7:4] ? 4'd15 : left[3:0];
  assign waiting = ready == 4'd0 ? 4'd0 : |there[7:4] ? 4'd15 : there[3:0];

  always @(posedge clk or negedge in_n)
    if (!in_n) begin
      skid <= 0; held <= 0; iw <= 0; ir <= 0; in <= 0; got_in <= 0;
    end else begin
      if (hpush & (~held | put_in)) begin skid <= d; held <= 1; end else if (put_in) held <= 0;
      got_in <= get_in;
      iw <= iw + {6'd0, put_in}; ir <= ir + {6'd0, get_in};
      in <= in + {7'd0, put_in} - {7'd0, get_in};
    end
  always @(posedge clk or negedge out_n)
    if (!out_n) begin
      ow <= 0; or_ <= 0; out <= 0; got_out <= 0;
    end else begin
      got_out <= get_out;
      ow <= ow + {6'd0, put_out}; or_ <= or_ + {6'd0, get_out};
      out <= out + {7'd0, put_out} - {7'd0, get_out};
    end
endmodule
`default_nettype wire
