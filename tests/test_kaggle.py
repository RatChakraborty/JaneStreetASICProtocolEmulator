import http.client
import io
import urllib.error

import pytest

from asicgen import kaggle


def _answers(*queue):
    queue = list(queue)

    def reply(*_, **__):
        a = queue.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    return reply


def test_wait_finds_replies_while_the_state_is_refused(monkeypatch):
    monkeypatch.setattr(kaggle, "BLIND_S", 0)
    naps, no = [], kaggle.NotReady("nothing yet")
    monkeypatch.setattr(kaggle, "status", _answers(kaggle.RateLimited("429"), kaggle.RateLimited("429"), "RUNNING", "COMPLETE"))
    monkeypatch.setattr(kaggle, "_replies", _answers(kaggle.RateLimited("429"), no, {"job": "j"}))   # none while it runs
    monkeypatch.setattr(kaggle.time, "sleep", naps.append)
    assert kaggle.wait("r", "j", poll_s=10) == {"job": "j"}
    assert naps == [kaggle.LIMITED_S, 10, 10]


def test_wait_reports_a_job_that_failed(monkeypatch):
    monkeypatch.setattr(kaggle, "_replies", _answers(kaggle.NotReady("job wrote no replies\nout of memory")))
    monkeypatch.setattr(kaggle, "status", _answers("ERROR"))
    with pytest.raises(RuntimeError, match="out of memory"):
        kaggle.wait("r", "j")


def test_wait_gives_up_when_kaggle_stays_unreachable(monkeypatch):
    monkeypatch.setattr(kaggle, "BLIND_S", 0)
    monkeypatch.setattr(kaggle, "_replies", _answers(*[RuntimeError("down")] * 9))
    monkeypatch.setattr(kaggle, "status", _answers(*[RuntimeError("down")] * 9))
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
    assert naps == [0, kaggle.PUSH_SPACING_S, 0, kaggle.PUSH_SPACING_S]
    with pytest.raises(kaggle.RateLimited):
        kaggle._turn("push", wait=False)


def test_newer_models_get_every_sample_and_room_to_reason(monkeypatch):
    sent = []
    monkeypatch.setattr(kaggle, "submit_gguf", lambda *a, **k: sent.append((a, k)) or a[6])
    q = [{"role": "user", "content": "x" * 9000}]
    reqs = [kaggle.request("a", q, n=3, max_tokens=9000), kaggle.request("b", q, n=1, max_tokens=2500)]
    assert kaggle.submit("j", "qwen4-35b", reqs, kernel="k") == "k-q4"
    (_, _, _, _, rows, _, _), more = sent[0]
    assert [r["id"] for r in rows] == ["a", "b", "a", "a"]       # every question once before any is repeated
    assert rows[0]["max_tokens"] == 9000 + kaggle.REASONING and all(r["n"] == 1 for r in rows)
    assert more["context"] >= 9000 + kaggle.REASONING + 3000 and more["slots"] * more["context"] <= 131072


def test_wait_does_not_spend_output_requests_while_the_state_is_unknown(monkeypatch):
    monkeypatch.setattr(kaggle, "status", _answers(RuntimeError("429"), RuntimeError("429"), "COMPLETE"))
    monkeypatch.setattr(kaggle, "_replies", _answers({"job": "j"}))
    slept = []
    monkeypatch.setattr(kaggle.time, "sleep", slept.append)
    assert kaggle.wait("r", "j") == {"job": "j"}
    assert len(slept) == 2


def test_wait_asks_once_for_the_state_of_an_ended_job(monkeypatch):
    monkeypatch.setattr(kaggle, "status", _answers("COMPLETE"))
    monkeypatch.setattr(kaggle, "_replies", _answers(kaggle.RateLimited("429"), kaggle.RateLimited("429"), {"job": "j"}))
    monkeypatch.setattr(kaggle.time, "sleep", lambda s: None)
    assert kaggle.wait("r", "j") == {"job": "j"}


def test_a_ref_can_name_a_version(monkeypatch):
    monkeypatch.setenv("KAGGLE_OWNER", "me")
    kaggle.owner.cache_clear()
    assert kaggle._name("a@v9") == dict(userName="me", kernelSlug="a", versionLabel="v9")
    assert kaggle._name("a") == dict(userName="me", kernelSlug="a")
    kaggle.owner.cache_clear()


class Answer:
    """An HTTP response whose body is data, or that breaks while it is read."""

    def __init__(self, data):
        self.data = data

    def read(self, *_):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


BROKEN = [http.client.IncompleteRead(b"{"), http.client.RemoteDisconnected("closed"), b"<html>502</html>", b"", b"\xff\xfe\xfd"]


@pytest.mark.parametrize("data", BROKEN, ids=lambda d: type(d).__name__ + str(d)[:12])
def test_wait_asks_again_after_a_broken_answer(monkeypatch, tmp_path, data):
    """Both for the state of the job and for the file with its replies."""
    monkeypatch.setenv("KAGGLE_OWNER", "me")
    kaggle.owner.cache_clear()
    monkeypatch.setattr(kaggle, "GATES", tmp_path)
    monkeypatch.setattr(kaggle, "SPACING_S", 0)
    monkeypatch.setattr(kaggle.time, "sleep", lambda s: None)
    done, files = Answer(b'{"status": "COMPLETE"}'), Answer(b'{"files": [{"fileName": "replies.json", "url": "u"}]}')
    monkeypatch.setattr(kaggle.urllib.request, "urlopen", _answers(Answer(data), done, files, Answer(data), files, Answer(b'{"job": "j"}')))
    assert kaggle.wait("r", "j", poll_s=0) == {"job": "j"}
    kaggle.owner.cache_clear()


@pytest.mark.parametrize("header,pause", [("7", 12), ("Mon, 28 Dec 2026 12:00:00 GMT", kaggle.REFUSED_S + 5), (None, kaggle.REFUSED_S + 5)])
def test_a_refusal_is_understood_with_any_retry_header(monkeypatch, header, pause):
    turns = []
    monkeypatch.setattr(kaggle, "_turn", lambda kind, pause=0.0, wait=True: turns.append(pause))
    refused = urllib.error.HTTPError("u", 429, "no", {"Retry-After": header} if header else {}, io.BytesIO(b"slow down"))
    monkeypatch.setattr(kaggle.urllib.request, "urlopen", _answers(refused))
    with pytest.raises(kaggle.RateLimited):
        kaggle._call("GetKernelSessionStatus")
    assert turns == [0.0, pause]
