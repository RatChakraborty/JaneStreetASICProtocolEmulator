"""Reference solutions that show every hidden task can be solved. Never used in a prompt."""
from asicgen.tio.lang import parse

START = "(adv 600)"
OUT8 = "(set TX 0) (adv 240) (repeat 8 (set TX (and d 1)) (let d (shr d 1)) (adv 240)) (set TX 1) (adv 480)"
LIN8 = "(set TX 0) (adv 3125) (repeat 8 (set TX (and d 1)) (let d (shr d 1)) (adv 3125)) (set TX 1) (adv 3125)"
MDC = "(adv 12) (set MDC 1) (adv 12) (set MDC 0)"
WIEGAND = """(if (and b 1) (seq (set D1 0)) (seq (set D0 0))) (adv 3000) (set D0 1) (set D1 1) (adv 27000)"""
PAR = "(let p (xor p (shr {0} 15))) (let {0} (shl {0} 1))"

TEXT = {
    "ps2_rx": ["""(loop (let d 0) (let p 0) (wait CLK 0) (wait CLK 1)
        (repeat 8 (wait CLK 0) (let d (or (shr d 1) (shl (in DAT) 7))) (let p (xor p (in DAT))) (wait CLK 1))
        (wait CLK 0) (let p (xor p (in DAT))) (wait CLK 1) (wait CLK 0) (wait CLK 1)
        (push (or d (shl (xor p 1) 8))))"""],
    "i2s_tx": [f"""(set BCLK 0) (set WS 1) (set SD 0) (let w 1) (let q 0) {START}
        (loop (pull d) (let w (xor w 1)) (set WS w) (set SD q) (adv 20) (set BCLK 1) (adv 20) (set BCLK 0)
          (repeat 15 (set SD (shr d 15)) (let d (shl d 1)) (adv 20) (set BCLK 1) (adv 20) (set BCLK 0))
          (let q (shr d 15)))"""],
    "dmx_tx": [f"""(set TX 1) {START} (pull d) (set TX 0) (adv 6300) (set TX 1) (adv 900) {OUT8}
        (loop (pull d) {OUT8})"""],
    "mdio_read": [f"""(set MDC 0) {START} (pull d) (let d (shl d 2)) (repeat 32 (oe MDIO 0) {MDC})
        (repeat 14 (oe MDIO (xor (shr d 15) 1)) (let d (shl d 1)) {MDC}) (oe MDIO 0) {MDC} {MDC} (let q 0)
        (repeat 16 (adv 12) (let q (or (shl q 1) (in MDIO))) (set MDC 1) (adv 12) (set MDC 0)) (push q)"""],
    "lin_header": [f"""(set TX 1) {START} (loop (pull i) (set TX 0) (adv 43750) (set TX 1) (adv 4000)
        (let d 85) {LIN8}
        (let p (xor (xor i (shr i 1)) (xor (shr i 2) (shr i 4))))
        (let q (xor (xor (shr i 1) (shr i 3)) (xor (shr i 4) (shr i 5))))
        (let d (or i (or (shl (and p 1) 6) (shl (and (xor q 1) 1) 7)))) {LIN8} (adv 1000))"""],
    "quadrature": ["""(let last 0) (let pos 0)
        (loop (adv 20) (let b (or (shl (in B) 1) (xor (in A) (in B)))) (let x (and (sub b last) 3)) (let last b)
          (if x (seq (if (eq x 1) (seq (let pos (add pos 1))) (seq (let pos (sub pos 1)))) (push pos)) (seq)))"""],
    "dht_read": [f"""{START} (loop (pull d) (oe DATA 1) (adv 62000) (oe DATA 0) (wait DATA 1) (wait DATA 0)
        (wait DATA 1) (wait DATA 0)
        (repeat 5 (let q 0) (repeat 8 (wait DATA 1) (adv 2700) (let q (or (shl q 1) (in DATA))) (wait DATA 0))
          (push q)))"""],
    "qspi_read": [f"""(set CS 1) (set SCK 0) {START} (pull d) (pull e) (set CS 0)
        (repeat 2 (repeat 16 (oe IO0 (xor (shr d 15) 1)) (let d (shl d 1)) (adv 5) (set SCK 1) (adv 5) (set SCK 0))
          (let d e)) (oe IO0 0)
        (repeat 8 (adv 5) (set SCK 1) (adv 5) (set SCK 0))
        (repeat 4 (let q 0) (repeat 2 (adv 5)
            (let q (or (shl q 4) (or (or (shl (in IO3) 3) (shl (in IO2) 2)) (or (shl (in IO1) 1) (in IO0)))))
            (set SCK 1) (adv 5) (set SCK 0)) (push q)) (adv 5) (set CS 1)"""],
    "lcd8080": [f"""(set WR 1) {START} (loop (pull d) (set DC (shr d 8))
        {' '.join(f'(set D{i} (shr d {i}))' for i in range(8))} (adv 5) (set WR 0) (adv 10) (set WR 1) (adv 5))"""],
    "wiegand_tx": [f"""(set D0 1) (set D1 1) {START} (pull a) (pull c) (let a (shl a 8)) (let x a) (let y c) (let p 0)
        (repeat 8 {PAR.format('x')}) (repeat 4 {PAR.format('y')}) (let b p) {WIEGAND}
        (repeat 8 (let b (shr a 15)) (let a (shl a 1)) {WIEGAND}) (let p 1) (repeat 12 {PAR.format('y')})
        (repeat 16 (let b (shr c 15)) (let c (shl c 1)) {WIEGAND}) (let b p) {WIEGAND}"""],
    "uart_duplex": [f"""(set TX 1) {START} (loop (pull d) (let p 0) (set TX 0) (adv 60)
        (repeat 8 (set TX (and d 1)) (let p (xor p d)) (let d (shr d 1)) (adv 60)) (set TX (and p 1)) (adv 60)
        (set TX 1) (adv 60))""", """(loop (wait RX 0) (adv 30) (let d 0) (let p 0)
        (repeat 8 (adv 60) (let d (or (shr d 1) (shl (in RX) 7))) (let p (xor p (in RX))))
        (adv 60) (let p (xor p (in RX))) (adv 60) (push (or d (shl p 8))))"""],
}
SOLUTIONS = {n: [parse(t) for t in ts] for n, ts in TEXT.items()}
