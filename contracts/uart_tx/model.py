import random


class Model:
    def __init__(self):
        self.wave = None

    def outputs(self, i):
        if self.wave is None or not i["rst_n"]:
            return {"tx": None, "busy": None}
        return {"tx": self.wave[0] if self.wave else 1, "busy": int(bool(self.wave))}

    def step(self, i):
        if not i["rst_n"]:
            self.wave = []
        elif self.wave:
            self.wave.pop(0)
        elif self.wave is not None and i["start"]:
            bits = [0] + [(i["data"] >> k) & 1 for k in range(8)] + [1]
            self.wave = [b for b in bits for _ in range(i["divisor"] + 1)]


def scenarios():
    def v(start=0, data=0, divisor=3, rst_n=1):
        return {"rst_n": rst_n, "start": start, "data": data, "divisor": divisor}
    rst = [v(rst_n=0)] * 2
    out = {"idle": rst + [v()] * 4}
    for d, div in ((0x00, 3), (0xFF, 3), (0xA5, 3), (0x01, 0), (0x80, 1), (0x5A, 15), (0x33, 200)):
        out[f"byte_{d:02x}_div{div}"] = rst + [v(1, d, div)] + [v(0, 0, div)] * (10 * (div + 1) + 3)
    out["data_changes_while_busy"] = rst + [v(1, 0xC3)] + [v(0, k & 255) for k in range(45)]
    out["start_held"] = rst + [v(1, 0x96)] * 100
    out["start_while_busy"] = rst + [v(1, 0x0F)] + [v(1, 0xF0)] * 39 + [v()] * 50
    out["reset_mid_byte"] = rst + [v(1, 0)] + [v()] * 9 + [v(rst_n=0)] + [v()] * 5 + [v(1, 0x77)] + [v()] * 45
    r = random.Random(2)
    out["random"] = rst + [v(int(r.random() < .1), r.randrange(256), 1) for _ in range(600)]
    return out
