// Random traffic through the deep queues against counters: every value arrives once and in order, and no count is ever wrong.
`timescale 1ns / 1ps
module deep_tb;
  reg clk = 0, rst_n = 0, start = 0, stop = 0, hpush = 0, hpop = 0, pop = 0, push = 0;
  reg [15:0] d = 0, fout = 0;
  wire [15:0] head, fin;
  wire [3:0] waiting, free;
  wire fin_ok, fout_ok;
  deep dut (.clk(clk), .rst_n(rst_n), .start(start), .stop(stop), .hpush(hpush), .hpop(hpop), .d(d), .head(head), .waiting(waiting),
            .free(free), .pop(pop), .push(push), .fout(fout), .fin(fin), .fin_ok(fin_ok), .fout_ok(fout_ok));
  always #5 clk = ~clk;
  integer n, seed = 1, host = 0, lane_rate = 0, host_rate = 0, bad = 0, moved = 0, most_in = 0, most_out = 0, flush = 0;
  integer a = 0, b = 0, c = 0, e = 0;            // sent by the host, taken by the lane, given by the lane, taken by the host
  task fail(input [8 * 40:1] why); begin bad = bad + 1; if (bad < 9) $display("%0t %0s a=%0d b=%0d c=%0d e=%0d", $time, why, a, b, c, e); end endtask
  initial begin
    repeat (3) @(negedge clk);
    rst_n = 1;
    repeat (3) @(negedge clk);
    for (n = 0; n < 1000000; n = n + 1) begin
      @(negedge clk);
      if (n % 5000 == 0) begin lane_rate = $random(seed) & 15; host_rate = $random(seed) & 15; end
      // The lane acts on what it sees in the same clock, as the processor does.
      pop = fin_ok & (($random(seed) & 15) < lane_rate);
      if (pop && fin !== b[15:0]) fail("lane got a wrong value");
      if (pop) begin b = b + 1; moved = moved + 1; end
      push = (($random(seed) & 15) >= lane_rate);
      fout = c;
      if (push & fout_ok) c = c + 1;
      push = push & fout_ok;
      // The host does one thing every few clocks. Its real link needs 16 clocks and more per bit.
      host = host + 1;
      hpush = 0; hpop = 0; start = 0; stop = 0;
      if (flush > 0) flush = flush - 1;
      else if (host > 5) begin
        host = 0;
        if (free != 0 && ($random(seed) & 15) < host_rate) begin hpush = 1; d = a; a = a + 1; end
        else if (waiting != 0) begin
          hpop = 1;
          if (head !== e[15:0]) fail("host got a wrong value");
          e = e + 1; moved = moved + 1;
        end
        if (a - b > most_in) most_in = a - b;
        if (c - e > most_out) most_out = c - e;
        if (free > 128 - (a - b) + 4 + 1) fail("too many free places reported");
        if (waiting > c - e + 1) fail("too many values reported");
      end
      if (n % 50000 == 49999) begin              // both queues are emptied, and count from new values
        stop = 1; start = 1; hpush = 0; hpop = 0; push = 0; pop = 0; flush = 20;
        @(negedge clk); stop = 0; start = 0; @(negedge clk); @(negedge clk);
        if (fin_ok || waiting != 0 || free != 15) fail("not empty after the flush");
        a = 7 * n; b = a; c = 9 * n; e = c;
      end
    end
    if (most_in < 128 || most_out < 128) fail("a queue was never full");
    $display("%0s moved %0d, deepest %0d and %0d", bad ? "FAIL" : "PASS", moved, most_in, most_out);
    $finish;
  end
endmodule
