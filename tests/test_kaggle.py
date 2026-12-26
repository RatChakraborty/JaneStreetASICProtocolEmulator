import pytest

from asicgen import kaggle


def test_wait_survives_rate_limits(monkeypatch):
    answers = [kaggle.RateLimited("429"), kaggle.RateLimited("429"), "RUNNING", "COMPLETE"]

    def status(ref):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    naps = []
    monkeypatch.setattr(kaggle, "status", status)
    monkeypatch.setattr(kaggle, "fetch", lambda ref, job: {"job": job})
    monkeypatch.setattr(kaggle.time, "sleep", naps.append)
    assert kaggle.wait("r", "j", poll_s=10) == {"job": "j"}
    assert naps == [10, 20, 10]


def test_wait_gives_up_when_kaggle_stays_unreachable(monkeypatch):
    def status(ref):
        raise RuntimeError("down")
    monkeypatch.setattr(kaggle, "status", status)
    monkeypatch.setattr(kaggle.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="down"):
        kaggle.wait("r", "j")


def test_requests_take_turns_and_all_pause_after_a_refusal(monkeypatch, tmp_path):
    now, naps = [1000.0], []

    def sleep(s):
        naps.append(s)
        now[0] += s

    monkeypatch.setattr(kaggle.time, "time", lambda: now[0])
    monkeypatch.setattr(kaggle.time, "sleep", sleep)
    gate = tmp_path / "gate"
    kaggle._turn(gate=gate)
    kaggle._turn(gate=gate)                      # a second process waits for its turn
    kaggle._turn(kaggle.REFUSED_S, gate=gate)    # Kaggle refused this one
    kaggle._turn(gate=gate)
    assert naps == [0, kaggle.SPACING_S, kaggle.REFUSED_S]
