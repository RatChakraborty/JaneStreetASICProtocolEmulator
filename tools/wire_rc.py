"""Compare the wire values the flow assumes before routing with those it extracts afterwards.

    python tools/wire_rc.py TECH.lef DESIGN.spef WIRELENGTH_UM

Prints resistance and capacitance per um from the technology file for each metal, and the averages over the routed design.
"""
import re
import sys

lef, spef, length = open(sys.argv[1]).read(), open(sys.argv[2]), float(sys.argv[3])
for m in re.finditer(r"^LAYER\s+(\w+)[^\n]*\n(.*?)^\s*END\s+\1", lef, re.M | re.S):
    if re.search(r"TYPE\s+ROUTING", m[2]):
        rows = [r.strip() for r in m[2].splitlines() if re.search(r"^\s*(RESISTANCE|CAPACITANCE|EDGECAP|WIDTH|THICK|DIRECTION)", r)]
        print("LEF", m[1], rows)
    elif re.search(r"TYPE\s+CUT", m[2]):
        print("LEF", m[1], [r.strip() for r in m[2].splitlines() if "RESISTANCE" in r])
units, mode, ground, couple, res, nets, vias = [], None, 0.0, 0.0, 0.0, 0, 0
for line in spef:
    if re.match(r"\*[CR]_UNIT", line):
        units.append(line.strip())
    elif line.startswith("*D_NET"):
        nets += 1
    elif line[0] == "*" and line.split()[0] in ("*CONN", "*CAP", "*RES", "*END"):
        mode = line.split()[0]
    elif mode == "*CAP" and line[0].isdigit():
        f = line.split()
        if len(f) == 3:
            ground += float(f[2])
        else:
            couple += float(f[3])
    elif mode == "*RES" and line[0].isdigit():
        res += float(line.split()[3])
        vias += 1
print("SPEF", units, "nets", nets, "segments", vias)
print(f"SPEF per um: ground {ground / length:.3e}, coupling {couple / length:.3e}, resistance with vias {res / length:.3e}")
