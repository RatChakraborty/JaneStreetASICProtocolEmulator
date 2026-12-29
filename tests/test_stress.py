"""The stress run must not report its own failures as results."""
import sys
import time
from types import SimpleNamespace

import pytest

from asicgen.contract import ROOT

sys.path.insert(0, str(ROOT / "tools"))
import stress  # noqa: E402


def test_a_missing_simulator_is_no_difference(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    log = stress.Log(tmp_path / "s.json")
    with pytest.raises(RuntimeError, match="iverilog|No such file"):
        stress.lanes(log, time.time() + 60)
    assert log.s == {}


def test_a_difference_is_recorded(tmp_path, monkeypatch):
    log, end = stress.Log(tmp_path / "s.json"), time.time() + 0.05
    monkeypatch.setattr(stress.subprocess, "run", lambda *a, **k: time.sleep(0.1) or SimpleNamespace(
        returncode=1, stdout="program 3: clock 1, address 0: a: model 1, rtl 0\n", stderr=""))
    stress.lanes(log, end)
    assert log.s["four_lane"]["programs"] == 0 and "program 3" in log.s["four_lane"]["differences"][0]


def test_a_part_that_fails_makes_the_run_fail(tmp_path, monkeypatch, capsys):
    def broken(log, end):
        raise OSError("disk full")
    monkeypatch.setattr(stress, "ROOT", tmp_path)
    monkeypatch.setattr(stress, "lanes", lambda log, end: log.add("four_lane", 5, 1, clocks=1, differences=[]))
    monkeypatch.setattr(stress, "chips", broken)
    monkeypatch.setattr(sys, "argv", ["stress.py", "r", "0"])
    with pytest.raises(SystemExit) as e:
        stress.main()
    assert e.value.code and "finished" not in capsys.readouterr().out
    assert "four_lane" in (tmp_path / "runs/r/stress.json").read_text()
