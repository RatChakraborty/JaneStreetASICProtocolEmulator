"""Host side of the chip's link. Runs on MicroPython (the demo board) and on CPython.

    spi = SoftSPI(baudrate=3_000_000, polarity=0, phase=0, sck=Pin(SCK), mosi=Pin(MOSI), miso=Pin(MISO))
    chip = Chip(spi, Pin(CS, Pin.OUT, value=1))
    chip.load(json.load(open("uart_tx.json")))      # made by: python asm.py uart_tx.s > uart_tx.json
    chip.send(0x55)
    value = chip.receive()

SCK must be at most 1/16 of the chip's clock, 3.75 MHz at 60 MHz.
"""
import time

WRITE, START, STOP, PUSH, POP, STATUS = 1, 2, 3, 4, 5, 6


class Chip:
    def __init__(self, spi, cs):
        self.spi, self.cs, self.out, self.into = spi, cs, 0, 0

    def _frame(self, cmd, channel, words=(), read=0):
        data = bytearray([cmd << 4 | channel])
        for w in words:
            data.append(w >> 8 & 255)
            data.append(w & 255)
        data += bytes(2 * read)
        back = bytearray(len(data))
        self.cs.value(0)
        self.spi.write_readinto(data, back)
        self.cs.value(1)
        back = back[len(data) - 2 * read:]
        return [back[i] << 8 | back[i + 1] for i in range(0, 2 * read, 2)]

    def load(self, program, lanes=4):
        """Stop all lanes, write a program image from the assembler and start its lanes."""
        for k in range(lanes):
            self._frame(STOP, k)
        image = program["image"]
        for a in range(0, len(image), 64):
            self._frame(WRITE, 0, [a] + image[a:a + 64])
        self.into, self.out = program["in"], program["out"]
        for lane in reversed(program["lanes"]):  # the order the evaluator uses: listeners first
            self._frame(START, lane["channel"], [lane["entry"]])

    def status(self, channel=0):
        """(running, values waiting to be received, free places for values to send)"""
        v = self._frame(STATUS, channel, read=1)[0]
        return v >> 15, v >> 8 & 15, v & 15

    def send(self, *values, channel=None, timeout_ms=1000):
        ch = self.into if channel is None else channel
        values = list(values)
        for _ in range(timeout_ms + 1):
            free = self.status(ch)[2]
            if free:
                self._frame(PUSH, ch, values[:free])
                values = values[free:]
            if not values:
                return
            time.sleep(0.001)
        raise OSError("the program does not take values")

    def receive(self, channel=None, timeout_ms=1000):
        ch = self.out if channel is None else channel
        for _ in range(timeout_ms + 1):
            if self.status(ch)[1]:
                return self._frame(POP, ch, read=1)[0]
            time.sleep(0.001)
        raise OSError("no value from the program")

    def stop(self, channel):
        self._frame(STOP, channel)
