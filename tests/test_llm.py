import io
import urllib.error

import pytest

from asicgen import llm

MSG = [{"role": "user", "content": "hi"}]


def reply(path, body, timeout=0):
    return {"usage": {"prompt_tokens": 1000, "completion_tokens": 1000},
            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}


def fail(code):
    def http(path, body, timeout=0):
        raise urllib.error.HTTPError("u", code, "", {}, io.BytesIO(b"x"))
    return http


def test_ledger_and_cap(tmp_path):
    c = llm.Client(cap_usd=0.005, ledger=tmp_path / "l.jsonl", http=reply)
    assert c.chat(MSG, max_tokens=1000) == "ok"
    assert c.spent() == pytest.approx(0.0015)
    with pytest.raises(llm.BudgetExceeded):
        c.chat(MSG, max_tokens=4000)
    assert c.spent() == pytest.approx(0.0015)


def test_empty_balance_is_reported(tmp_path):
    with pytest.raises(llm.InsufficientBalance):
        llm.Client(ledger=tmp_path / "l", http=fail(402)).chat(MSG)


def test_server_errors_retry_then_fail(tmp_path):
    waits = []
    with pytest.raises(RuntimeError, match="503"):
        llm.Client(ledger=tmp_path / "l", http=fail(503), sleep=waits.append).chat(MSG)
    assert waits == [5, 10, 20]
