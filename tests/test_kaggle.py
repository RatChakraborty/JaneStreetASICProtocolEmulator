import pytest

from asicgen import kaggle


def _answers(*queue):
    queue = list(queue)

    def reply(*_):
        a = queue.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    return reply


def test_wait_finds_replies_while_the_state_is_refused(monkeypatch):
    naps, no = [], kaggle.NotReady("nothing yet")
    monkeypatch.setattr(kaggle, "_replies", _answers(kaggle.RateLimited("429"), no, no, {"job": "j"}))
    monkeypatch.setattr(kaggle, "status", _answers(kaggle.RateLimited("429"), "RUNNING"))
    monkeypatch.setattr(kaggle.time, "sleep", naps.append)
    assert kaggle.wait("r", "j", poll_s=10) == {"job": "j"}
    assert naps == [10, 10, 10]


def test_wait_reports_a_job_that_failed(monkeypatch):
    no = kaggle.NotReady("job wrote no replies\nout of memory")
    monkeypatch.setattr(kaggle, "_replies", _answers(no, no))
    monkeypatch.setattr(kaggle, "status", _answers("ERROR"))
    with pytest.raises(RuntimeError, match="out of memory"):
        kaggle.wait("r", "j")


def test_wait_gives_up_when_kaggle_stays_unreachable(monkeypatch):
    monkeypatch.setattr(kaggle, "_replies", _answers(*[RuntimeError("down")] * 9))
    monkeypatch.setattr(kaggle.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="down"):
        kaggle.wait("r", "j")


def test_requests_of_one_kind_take_turns_and_pause_after_a_refusal(monkeypatch, tmp_path):
    now, naps = [1000.0], []

    def sleep(s):
        naps.append(s)
        now[0] += s

    monkeypatch.setattr(kaggle, "GATES", tmp_path)
    monkeypatch.setattr(kaggle.time, "time", lambda: now[0])
    monkeypatch.setattr(kaggle.time, "sleep", sleep)
    kaggle._turn("push")
    kaggle._turn("push")                             # a second process waits for its turn
    kaggle._turn("push", pause=kaggle.REFUSED_S)     # Kaggle refused this one
    kaggle._turn("output")                           # another kind is not held up
    kaggle._turn("push")
    assert naps == [0, kaggle.SPACING_S, 0, kaggle.REFUSED_S]
    with pytest.raises(kaggle.RateLimited):
        kaggle._turn("push", wait=False)
