"""The host tool on the RTL, with a program from each chip's own assembler."""
import os
import subprocess
import sys

import find_libpython
import pytest
from cocotb_tools import config

from asicgen.bench import chipbench
from asicgen.contract import ROOT


@pytest.mark.parametrize("name,free", [("four_lane", 4), ("system-1_t43", 4), ("t43_deep", 15), ("evolved_e643", 15)])
def test_tool_on_rtl(tmp_path, name, free):
    d = ROOT / "designs" / name
    assert chipbench.build(sorted(d.glob("*.sv")), tmp_path / "chip.vvp") is None
    env = dict(os.environ, COCOTB_TEST_MODULES="asicgen.bench.tool_check", COCOTB_TOPLEVEL="bench_tb", TOPLEVEL_LANG="verilog",
               PYGPI_PYTHON_BIN=sys.executable, PYTHONPATH=str(ROOT), DESIGN=str(d), FREE=str(free), COCOTB_TRUST_INERTIAL_WRITES="1",
               COCOTB_RESULTS_FILE=str(tmp_path / "r.xml"),
               GPI_USERS=f"{find_libpython.find_libpython()};{config.pygpi_entry_point()}")
    r = subprocess.run(["vvp", "-n", "-m", str(config.lib_entry("vpi", "icarus")), str(tmp_path / "chip.vvp")], env=env,
                       cwd=tmp_path, capture_output=True, text=True, timeout=100, stdin=subprocess.DEVNULL)
    assert "PASS=1 FAIL=0" in r.stdout, r.stdout[-3000:] + r.stderr[-2000:]
