import random


class Model:
    def __init__(self):
        self.q = None  # unknown until reset

    def outputs(self, i):
        if self.q is None:
            return {"rdata": None, "full": None, "empty": None}
        if not i["rst_n"]:  # sync or async reset are both allowed
            return {"rdata": None, "full": None, "empty": None}
        return {"rdata": self.q[0] if self.q else None,
                "full": int(len(self.q) == 8), "empty": int(not self.q)}

    def step(self, i):
        if not i["rst_n"]:
            self.q = []
            return
        if self.q is None:
            return
        push, pop = i["push"] and len(self.q) < 8, i["pop"] and self.q
        if pop:
            self.q.pop(0)
        if push:
            self.q.append(i["wdata"])


def v(push=0, wdata=0, pop=0, rst_n=1):
    return {"rst_n": rst_n, "push": push, "wdata": wdata, "pop": pop}


def scenarios():
    r = random.Random(1)
    rst = [v(rst_n=0)] * 2
    out = {
        "reset_state": rst + [v()] * 3,
        "single": rst + [v(1, 0xA5), v(), v(pop=1), v()],
        "fill_then_drain": rst + [v(1, 17 * k) for k in range(8)] + [v()] + [v(pop=1)] * 8 + [v()],
        "push_when_full": rst + [v(1, k) for k in range(8)] + [v(1, 99)] * 2 + [v(pop=1)] * 9 + [v()],
        "push_pop_when_full": rst + [v(1, k) for k in range(8)] + [v(1, 99, 1)] + [v(pop=1)] * 8 + [v()],
        "push_pop_when_empty": rst + [v(1, 7, 1), v(), v(pop=1), v()],
        "pop_when_empty": rst + [v(pop=1)] * 3 + [v(1, 3), v(), v(pop=1), v()],
        "reset_mid_operation": rst + [v(1, k) for k in range(5)] + [v(1, 9, 0, 0)] + [v(), v(1, 4), v(), v(pop=1), v()],
    }
    for name, p, q in (("random_balanced", .5, .5), ("random_pushy", .8, .4), ("random_poppy", .4, .8)):
        out[name] = rst + [v(int(r.random() < p), r.randrange(256), int(r.random() < q)) for _ in range(300)]
    return out
