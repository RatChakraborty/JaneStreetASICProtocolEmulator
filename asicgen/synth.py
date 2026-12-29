"""Synthesis to the real SG13CMOS5L cells. Area excludes routing and clock tree."""
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .contract import ROOT

# The commit of the PDK that the layout flow uses.
LIB_URL = ("https://raw.githubusercontent.com/IHP-GmbH/IHP-Open-PDK/e73adb4045731ddec21634146d536380057f6a26/ihp-sg13cmos5l/libs.ref/"
           "sg13cmos5l_stdcell/lib/sg13cmos5l_stdcell_typ_1p20V_25C.lib")
LIB_SHA256 = "34163f3e7de9f854afac57332ba06f1739b78e7ac35660a8a5ddd39c570124ad"

LOCK = threading.Lock()

# Yosys's default liberty flow, plus sizing and a timing report.
ABC = ("strash; &get -n; &fraig -x; &put; scorr; dc2; strash; &get -n; &dch -f; &nf -D {d}; &put; "
       "buffer -c; topo; upsize -D {d}; dnsize -D {d}; stime -p\n")
RUN = "import sys, yowasp_yosys; sys.exit(yowasp_yosys.run_yosys(sys.argv[1:]))"


@dataclass
class SynthResult:
    ok: bool
    area_um2: float = 0.0
    cells: int = 0
    delay_ps: float = 0.0  # combinational only, no clock-to-q, setup or wires
    log: str = ""
    by_type: dict = field(default_factory=dict)


def _download(tries=3):
    for k in range(tries):
        try:
            return urllib.request.urlopen(LIB_URL, timeout=60).read()
        except (OSError, http.client.HTTPException) as e:
            error = e
        if k < tries - 1:
            time.sleep(5 * (k + 1))
    # An OSError, because callers take a RuntimeError for a design that does not synthesize.
    raise OSError(f"cannot download the cell library, which the first synthesis needs: {error!r} at {LIB_URL}") from error


def liberty(path=ROOT / ".cache" / "sg13cmos5l_typ.lib"):
    if path.exists():
        return path
    with LOCK:                                 # threads that start together need one download
        if not path.exists():
            path.parent.mkdir(exist_ok=True)
            data = _download()
            if hashlib.sha256(data).hexdigest() != LIB_SHA256:
                raise OSError(f"the cell library at {LIB_URL} is not the file with the hash LIB_SHA256")
            tmp = path.with_suffix(f".{os.getpid()}-{threading.get_ident()}")
            tmp.write_bytes(data)
            os.replace(tmp, path)              # several runs may start at once, and none may read half a file
    return path


def _yosys(script, work, timeout):
    return subprocess.run([sys.executable, "-c", RUN, "-p", script], cwd=work, capture_output=True,
                          text=True, timeout=timeout)


def elaborate(rtl, top, timeout=60):
    """Check that a hierarchy with black boxes connects up."""
    with tempfile.TemporaryDirectory() as td:
        Path(td, "dut.sv").write_text(rtl)
        r = _yosys(f"read_verilog -sv dut.sv; hierarchy -check -top {top}; proc; check -assert", td, timeout)
        return SynthResult(r.returncode == 0, log=(r.stdout + r.stderr)[-3000:] if r.returncode else "")


def synthesize(rtl, top, clock_ns=16.0, timeout=120):
    """Reject latches, combinational loops and multiple drivers, then report area."""
    lib = liberty()
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        (work / "dut.sv").write_text(rtl)
        shutil.copy(lib, work / "cells.lib")  # the WASI build cannot follow links
        (work / "abc.script").write_text(ABC.format(d=int(clock_ns * 1000)))
        script = (f"read_verilog -sv dut.sv; hierarchy -check -top {top}; proc; check -assert; "
                  "select -assert-none t:$dlatch t:$_DLATCH_*; "
                  f"synth -flatten -top {top}; dfflibmap -liberty cells.lib; "
                  "abc -liberty cells.lib -script abc.script; opt_clean; "
                  "select -assert-none t:$_* t:$dlatch; "
                  "tee -q -o stat.json stat -liberty cells.lib -json")
        try:
            r = _yosys(script, work, timeout)
        except subprocess.TimeoutExpired:
            return SynthResult(False, log="synthesis timeout")
        if r.returncode:
            return SynthResult(False, log=(r.stdout + r.stderr)[-3000:])
        d = json.loads((work / "stat.json").read_text())["design"]
        delays = re.findall(r"Delay\s*=\s*([\d.]+)\s*ps", re.sub(r"\x1b\[[\d;]*m", "", r.stdout))
        return SynthResult(True, float(d["area"] if d["num_cells"] else 0), int(d["num_cells"]),
                           float(delays[-1]) if delays else 0.0, "", d.get("num_cells_by_type", {}))
