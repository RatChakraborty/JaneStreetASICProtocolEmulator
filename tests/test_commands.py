"""Mistakes on the command line of the agents."""
import subprocess
import sys

import pytest

from asicgen.contract import ROOT


def error(*args):
    r = subprocess.run([sys.executable, "-m", *args], capture_output=True, text=True, cwd=ROOT, timeout=100)
    assert r.returncode == 2 and "Traceback" not in r.stderr, r.stderr
    return r.stderr


@pytest.mark.parametrize("agent", ["controller", "verifier", "architect", "programmer", "improver", "gen.designer", "system", "optimizer"])
def test_a_run_that_does_not_exist_is_named(agent):
    assert "there is no run named no-such-run" in error(f"asicgen.{agent}", "no-such-run", "show")


@pytest.mark.parametrize("args,message", [
    (("controller", "no-such-run", "start"), "--modules"), (("programmer", "no-such-run", "start"), "directory"),
    (("improver", "no-such-run", "start"), "directory")])
def test_a_missing_argument_is_named(args, message):
    assert message in error(f"asicgen.{args[0]}", *args[1:])
    assert not (ROOT / "runs" / "no-such-run").exists()


@pytest.mark.parametrize("more,file", [((), "contracts/fifoo/contract.json"), (("--suites", "s"), "runs/s/suites/fifoo.json")])
def test_a_module_that_does_not_exist_starts_no_run(more, file):
    assert f"there is no {file}" in error("asicgen.controller", "no-such-run", "start", "--modules", "fifoo", *more)
    assert not (ROOT / "runs" / "no-such-run").exists()
