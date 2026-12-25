"""The host interface every design must implement, so one evaluator can run them all."""

TEXT = """Host link, the same for every design. It is SPI mode 0 with the most significant bit first:
ui_in[0] is SCK, ui_in[1] is CS (active low), ui_in[2] is MOSI and uo_out[0] is MISO. The host changes them at any
time relative to clk, so synchronize them. SCK has a period of at least 16 clocks, and CS falls at least 8 clocks
before the first rising edge of SCK and rises at least 8 clocks after the last falling edge. A frame lasts while CS is 0. Its first byte is
{command[3:0], channel[3:0]}:
1 WRITE: a 16-bit word address, then 16-bit words stored at that address and the following ones.
2 START: a 16-bit word address. The processor (lane) of this channel starts running there.
3 STOP: the lane of this channel stops and releases its pins.
4 PUSH: 16-bit words, each added to the channel's input FIFO, which programs read with pull.
5 POP: the chip sends 16-bit words from the channel's output FIFO, which programs fill with push. Each word is removed once
its last bit has been sent.
6 STATUS: the chip sends 16 bits, {running, 3'b0, values waiting in the output FIFO[3:0], 4'b0, free places in the
input FIFO[3:0]}, with counts limited to 15.
Replies start with the bit after the first byte and change when SCK falls. FIFOs hold at least 4 values. A single-lane chip
implements channel 0 only. The other 20 pins, ui_in[7:3], uo_out[7:1] and uio[7:0], are free for protocols."""

WRITE, START, STOP, PUSH, POP, STATUS = 1, 2, 3, 4, 5, 6
