"""DeepSeek client with a hard spending cap and a full log of every call.

The cap is checked before each call against the worst case at peak prices, so a call that
could exceed it is never sent. The ledger is written under .cache/ and is not committed.
"""
import json
import os
import time
import urllib.error
import urllib.request

from .contract import ROOT

URL = "https://api.deepseek.com"
MODEL = "deepseek-flash"
# USD per million tokens at peak, from third-party listings: check against DeepSeek's own page.
PRICE_IN, PRICE_OUT = 0.30, 1.20


class BudgetExceeded(RuntimeError):
    pass


class InsufficientBalance(RuntimeError):
    pass


def _http(path, body=None, timeout=900):
    # In the cloud session the proxy replaces this header with the saved key.
    key = os.environ.get("DEEPSEEK_API_KEY", "proxy-injected")
    req = urllib.request.Request(URL + path, json.dumps(body).encode() if body else None,
                                 {"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


class Client:
    def __init__(self, cap_usd=8.0, ledger=ROOT / ".cache" / "llm.jsonl", http=_http, sleep=time.sleep):
        self.cap, self.ledger, self.http, self.sleep = cap_usd, ledger, http, sleep

    def spent(self):
        if not self.ledger.exists():
            return 0.0
        return sum(json.loads(x)["usd"] for x in self.ledger.read_text().splitlines())

    def balance(self):
        return float(self.http("/user/balance", timeout=30)["balance_infos"][0]["total_balance"])

    def chat(self, messages, max_tokens=16000, json_mode=False, tag="", temperature=None):
        # A token covers at least one byte, so bytes bound the prompt tokens.
        worst = (len(json.dumps(messages).encode()) * PRICE_IN + max_tokens * PRICE_OUT) / 1e6
        spent = self.spent()
        if spent + worst > self.cap:
            raise BudgetExceeded(f"spent ${spent:.3f}, call could cost ${worst:.3f}, cap ${self.cap:.2f}")
        body = {"model": MODEL, "messages": messages, "max_tokens": max_tokens}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        if temperature is not None:
            body["temperature"] = temperature
        for attempt in range(4):
            try:
                r = self.http("/chat/completions", body)
                break
            except urllib.error.HTTPError as e:
                if e.code == 402:
                    raise InsufficientBalance("DeepSeek balance is empty") from e
                if e.code not in (429, 500, 502, 503) or attempt == 3:
                    raise RuntimeError(f"DeepSeek HTTP {e.code}: {e.read()[:500]!r}") from e
                self.sleep(5 * 2 ** attempt)
        u = r["usage"]
        usd = (u["prompt_tokens"] * PRICE_IN + u["completion_tokens"] * PRICE_OUT) / 1e6
        choice = r["choices"][0]
        self.ledger.parent.mkdir(exist_ok=True)
        with self.ledger.open("a") as f:
            f.write(json.dumps(dict(time=time.time(), tag=tag, usd=usd, usage=u, messages=messages,
                                    reply=choice["message"]["content"], finish=choice["finish_reason"])) + "\n")
        if choice["finish_reason"] == "length":
            raise RuntimeError("reply was cut off: raise max_tokens")
        return choice["message"]["content"]
