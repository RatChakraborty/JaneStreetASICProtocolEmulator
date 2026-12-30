"""Assembler for this chip: python asm.py PROGRAM [--list]. ISA.md explains the language."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
from asicgen.gen import asm  # noqa: E402


def assemble(text):
    return asm.assemble(json.loads((HERE / "table.json").read_text()), text)


if __name__ == "__main__":
    asm.main(json.loads((HERE / "table.json").read_text()), sys.argv[1:])
