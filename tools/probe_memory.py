"""List the Metal4 shapes of the SRAM macro inside the strip its abstract blocks (y 39.085 to 45.205 um).

    python tools/probe_memory.py MACRO.gds

The abstract splits each supply column at this strip. A power stripe may cross it only if the real layout has no
Metal4 of another net there. Metal4 is GDS layer 50 on this process, with datatype 0 for drawn metal.
"""
import sys

import klayout.db as kdb

ly = kdb.Layout()
ly.read(sys.argv[1])
top = max(ly.top_cells(), key=lambda c: c.bbox().area())
print("CELL", top.name, top.dbbox())
print("LAYERS", sorted((i.layer, i.datatype) for i in ly.layer_infos()))
m4 = kdb.Region(top.begin_shapes_rec(ly.layer(50, 0))).merged()
strip = kdb.Region(kdb.DBox(0, 39.085, 236.8, 45.205).to_itype(ly.dbu))
u = ly.dbu
print("METAL4 shapes", m4.count(), "in strip", (m4 & strip).count())
for p in (m4 & strip).each():
    b = p.bbox()
    print(f"STRIP x {b.left * u:.3f} {b.right * u:.3f} y {b.bottom * u:.3f} {b.top * u:.3f}")
for p in m4.each():
    b = p.bbox()
    print(f"SHAPE x {b.left * u:.3f} {b.right * u:.3f} y {b.bottom * u:.3f} {b.top * u:.3f}")
