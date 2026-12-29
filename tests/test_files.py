"""A process that dies while it saves must leave the state of the last save."""
import sys
from pathlib import Path

import pytest

from asicgen import synth
from asicgen.architect import Architect
from asicgen.contract import ROOT
from asicgen.controller import Run
from asicgen.gen.designer import Designer
from asicgen.optimizer import Optimizer
from asicgen.programmer import Programmer
from asicgen.tio import mine
from asicgen.verifier import Verifier

sys.path.insert(0, str(ROOT / "tools"))
from track_a import TrackA  # noqa: E402


@pytest.fixture
def dying(monkeypatch):
    """Call it, and every later write stops halfway."""
    real = Path.write_text

    def half(self, text, *a, **k):
        real(self, text[:len(text) // 2], *a, **k)
        raise OSError("no space left on device")
    return lambda: monkeypatch.setattr(Path, "write_text", half)


@pytest.mark.parametrize("agent", [Run, Verifier, Architect, Designer, Programmer, Optimizer, TrackA])
def test_an_interrupted_save_leaves_the_last_state(agent, tmp_path, dying):
    a = agent("r", root=tmp_path)
    a.s = {"round": 1, "job": None}
    a.save()
    dying()
    a.s["round"] = 2
    with pytest.raises(OSError):
        a.save()
    assert agent("r", root=tmp_path).s == {"round": 1, "job": None}
    assert len(list((tmp_path / "r").iterdir())) == 1


def test_an_interrupted_save_leaves_the_area_cache(tmp_path, dying, monkeypatch):
    monkeypatch.setattr(synth, "synthesize", lambda *a: synth.SynthResult(True, 5.0))
    path = tmp_path / "areas.json"
    mine.AreaModel(path)._areas(["one"])
    dying()
    with pytest.raises(OSError):
        mine.AreaModel(path)._areas(["two"])
    assert mine.AreaModel(path).db == {"one": 5.0}
