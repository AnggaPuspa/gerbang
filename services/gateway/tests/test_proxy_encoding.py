from __future__ import annotations

from typing import Any

from tests.conftest import add_token
from tests.test_proxy import INIT, LIST, call, post


async def test_upstream_asked_for_identity_encoding(gw: Any, mock: Any) -> None:
    app, c = gw
    mock.gzip = "negotiate"
    tok = add_token(app, "tok-1")
    for payload in (call("recall", {"query": "q"}), LIST, INIT):
        r = await post(c, tok, payload, **{"Accept-Encoding": "gzip"})
        assert r.status_code == 200 and "result" in r.json()
    assert {c["headers"]["accept-encoding"] for c in mock.calls} == {"identity"}


async def test_unexpected_compressed_upstream_is_decoded_not_corrupted(gw: Any, mock: Any) -> None:
    app, c = gw
    mock.gzip = "always"  # a misbehaving upstream that ignores Accept-Encoding
    tok = add_token(app, "tok-1")
    r = await post(c, tok, call("recall", {"query": "q"}))
    assert r.json()["result"]["content"][0]["text"] == "ok recall"
    assert "content-encoding" not in r.headers
    names = [t["name"] for t in (await post(c, tok, LIST)).json()["result"]["tools"]]
    assert names == ["list_banks", "recall", "reflect", "retain"]
