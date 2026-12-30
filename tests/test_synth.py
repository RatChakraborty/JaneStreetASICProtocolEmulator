"""Getting the cell library, without the network."""
import hashlib
import io
import re
import urllib.error
from concurrent.futures import ThreadPoolExecutor

import pytest

from asicgen import synth
from asicgen.contract import ROOT

DOWN = urllib.error.HTTPError("u", 503, "Backend.max_conn reached", {}, None)


@pytest.fixture
def fetch(monkeypatch, tmp_path):
    """Call it with the answers of the server. It returns a function that gets the library, and the list of requests."""
    def start(*answers):
        answers, asked = list(answers), []

        def urlopen(url, timeout):
            asked.append(url)
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return io.BytesIO(a)
        monkeypatch.setattr(synth.urllib.request, "urlopen", urlopen)
        monkeypatch.setattr(synth.time, "sleep", lambda s: None)
        monkeypatch.setattr(synth, "LIB_SHA256", hashlib.sha256(b"cells").hexdigest())
        return lambda: synth.liberty(tmp_path / "cells.lib"), asked
    return start


def test_the_library_is_the_one_of_the_layout():
    pdk = re.search(r"PDK: (\w{40})", (ROOT / ".github/workflows/layout.yaml").read_text())[1]
    assert f"/{pdk}/" in synth.LIB_URL


def test_a_short_outage_does_not_matter(fetch):
    get, asked = fetch(DOWN, ConnectionResetError(), b"cells")
    assert get().read_bytes() == b"cells" and len(asked) == 3


@pytest.mark.parametrize("answers,message", [([DOWN] * 3, "cannot download the cell library"), ([b"other"], "hash")])
def test_a_missing_library_is_not_blamed_on_the_design(fetch, answers, message):
    get, _ = fetch(*answers)
    with pytest.raises(OSError, match=message):      # the callers turn a RuntimeError into feedback for the model
        get()


def test_threads_share_one_download(fetch):
    get, asked = fetch(b"cells")
    with ThreadPoolExecutor(4) as ex:
        assert len({f.result() for f in [ex.submit(get) for _ in range(8)]}) == 1
    assert len(asked) == 1
