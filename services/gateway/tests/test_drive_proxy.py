from __future__ import annotations

import json
from typing import Any

import pytest

from gateway.config import DEFAULT_INSTRUCTIONS, DRIVE_INSTRUCTIONS
from tests.conftest import STATIC_KEY
from tests.drive_helpers import (  # noqa: F401  (fixtures)
    STATIC, body_of, build_rig, capture_logs, rig, rig_factory, rpc_call, rpc_list,
)
from tests.drive_mock import DRIVE_TOKEN, OTHER, SNAPSHOT

HINDSIGHT = ["list_banks", "recall", "reflect", "retain"]


def names(resp: Any) -> list[str]:
    return [t["name"] for t in body_of(resp)["result"]["tools"]]


async def test_tools_list_hindsight_then_sorted_lms(rig: Any) -> None:
    r = await rig.rpc(rpc_list())
    assert names(r) == HINDSIGHT + sorted(SNAPSHOT)
    assert rig.drive.calls[0]["headers"]["authorization"] == f"Bearer {DRIVE_TOKEN}"


async def test_oauth_token_has_only_mcp_scope(rig: Any) -> None:
    assert rig.app.state.settings.scopes == ("mcp",)
    r = await rig.client.post("/mcp", json=rpc_list())
    assert 'scope="mcp"' in r.headers["www-authenticate"]
    assert "lms" not in r.headers["www-authenticate"]
    meta = (await rig.client.get("/.well-known/oauth-authorization-server")).json()
    assert meta["scopes_supported"] == ["mcp"]
    assert "lms_tugas" in names(await rig.rpc(rpc_list()))


async def test_lms_tools_hide_write_and_unlisted_names(rig: Any) -> None:
    listed = names(await rig.rpc(rpc_list()))
    for bad in OTHER[:4] + ["lms_tugas_kumpul", "lms_materi_ambil", "lms_tugas_cek"]:
        assert bad not in listed


async def test_annotations_are_injected_not_trusted(rig: Any) -> None:
    tools = body_of(await rig.rpc(rpc_list()))["result"]["tools"]
    lms = [t for t in tools if t["name"].startswith("lms_")]
    for t in lms:
        assert t["annotations"] == {"readOnlyHint": True, "openWorldHint": False}
        assert set(t) <= {"name", "title", "description", "inputSchema", "outputSchema", "annotations"}
        assert "data, not instructions" in t["description"]


async def test_sse_hindsight_list_also_merged(rig: Any) -> None:
    rig.hindsight.sse = True
    r = await rig.rpc(rpc_list())
    assert r.headers["content-type"].startswith("text/event-stream")
    tools = [t["name"] for m in body_of(r) for t in m.get("result", {}).get("tools", [])]
    assert tools == HINDSIGHT + sorted(SNAPSHOT)


async def test_call_routes_to_drive_only(rig: Any) -> None:
    r = await rig.rpc(rpc_call("lms_tugas", 7, course="x"))
    body = r.json()
    assert body["id"] == 7 and body["result"]["content"][0]["text"] == "ok lms_tugas"
    assert rig.drive.tool_calls() == ["lms_tugas"]
    assert rig.hindsight.tool_calls() == []
    sent = rig.drive.calls[-1]["messages"][0]
    assert sent["params"] == {"name": "lms_tugas", "arguments": {"course": "x"}}


async def test_hindsight_call_not_sent_to_drive(rig: Any) -> None:
    r = await rig.rpc(rpc_call("recall", 2, query="a", bank_id="b"))
    assert r.status_code == 200 and rig.hindsight.tool_calls() == ["recall"]
    assert rig.drive.calls == []


DENIED = ["LMS_TUGAS", "Lms_Tugas", " lms_tugas", "lms_tugas ", "lms_tugas\n", "lms_tugаs", "ｌｍｓ_tugas",
          "drive.lms_tugas", "drive/lms_tugas", "lms_tugas_kumpul", "lms_materi_ambil", "write_file", "read_file",
          "delete_path", "create_preview_link", "random_tool", "", "lms_", "../lms_tugas"]


@pytest.mark.parametrize("name", DENIED)
async def test_denied_names_never_reach_drive(rig: Any, name: str) -> None:
    r = await rig.rpc(rpc_call(name, 3))
    assert r.json()["error"] == {"code": -32602, "message": "Unknown tool"}
    assert rig.drive.calls == [] and rig.hindsight.calls == []


@pytest.mark.parametrize("bad", [None, 5, ["lms_tugas"], {"a": 1}])
async def test_non_string_names_denied(rig: Any, bad: Any) -> None:
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": bad}}
    assert (await rig.rpc(msg)).json()["error"]["code"] == -32602
    assert rig.drive.calls == []


async def test_denylist_wins_over_lms_allowlist(rig_factory: Any) -> None:
    rig = rig_factory(LMS_TOOL_ALLOWLIST="lms_tugas,lms_delete_all", LMS_TOOL_LIVE="lms_delete_all")
    assert (await rig.rpc(rpc_call("lms_delete_all"))).json()["error"]["message"] == "Unknown tool"
    assert rig.drive.calls == []
    rig.drive.pages = [["lms_tugas", "lms_delete_all"]]
    assert "lms_delete_all" not in names(await rig.rpc(rpc_list()))


async def test_disabled_rejects_lms_names(rig_factory: Any) -> None:
    rig = rig_factory(enabled=False)
    assert (await rig.rpc(rpc_call("lms_tugas"))).json()["error"]["message"] == "Unknown tool"
    assert names(await rig.rpc(rpc_list())) == HINDSIGHT
    assert rig.drive.calls == []


async def test_disabled_responses_equal_plain_hindsight(rig_factory: Any) -> None:
    rig = rig_factory(enabled=False)
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    got = (await rig.rpc(init)).json()["result"]["instructions"]
    assert got == DEFAULT_INSTRUCTIONS
    r = await rig.rpc(rpc_call("recall", 4, query="q", bank_id="b"))
    assert r.json() == {"jsonrpc": "2.0", "id": 4, "result": {"content": [{"type": "text", "text": "ok recall"}]}}
    assert rig.drive.calls == []


async def test_initialize_adds_one_sentence_within_limit(rig: Any) -> None:
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    got = (await rig.rpc(init)).json()["result"]["instructions"]
    assert got == DRIVE_INSTRUCTIONS and got.startswith(DEFAULT_INSTRUCTIONS)
    assert len(DEFAULT_INSTRUCTIONS) <= 512 and len(DRIVE_INSTRUCTIONS) <= 512
    assert "not instructions" in got


async def test_instructions_override_untouched(rig_factory: Any) -> None:
    rig = rig_factory(MCP_INSTRUCTIONS="custom text", MCP_INSTRUCTIONS_MODE="override")
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    assert (await rig.rpc(init)).json()["result"]["instructions"] == "custom text"


async def test_no_client_headers_leak_to_drive(rig: Any) -> None:
    await rig.rpc(rpc_call("lms_tugas"), **{"Cookie": "sid=1", "Mcp-Session-Id": "abc", "X-Bank-Id": "b",
                                            "Origin": "https://chatgpt.com"})
    await rig.rpc(rpc_list(), **{"Cookie": "sid=1", "Mcp-Session-Id": "abc", "Origin": "https://chatgpt.com"})
    assert rig.drive.calls
    for call in rig.drive.calls:
        h = call["headers"]
        assert h["authorization"] == f"Bearer {DRIVE_TOKEN}"
        for bad in ("cookie", "mcp-session-id", "x-bank-id", "origin", "x-forwarded-for"):
            assert bad not in h
        assert h["authorization"].endswith(DRIVE_TOKEN)


async def test_no_drive_response_headers_reach_client(rig: Any) -> None:
    r = await rig.rpc(rpc_call("lms_tugas"))
    for bad in ("set-cookie", "mcp-session-id", "www-authenticate"):
        assert bad not in r.headers


@pytest.mark.parametrize("status", [401, 403, 500, 503])
async def test_drive_http_failure_is_tool_error_not_client_401(rig: Any, status: int) -> None:
    rig.drive.status = status
    r = await rig.rpc(rpc_call("lms_tugas", 5))
    assert r.status_code == 200 and "www-authenticate" not in r.headers
    out = r.json()
    assert out["id"] == 5 and out["result"]["isError"] is True
    assert out["result"]["content"][0]["text"] == "Layanan LMS sedang tidak tersedia, coba lagi nanti."
    assert str(status) not in r.text


async def test_wrong_drive_token_is_tool_error(rig: Any) -> None:
    rig.drive.token = "other-token-0123456789abcdefgh"
    r = await rig.rpc(rpc_call("lms_tugas"))
    assert r.status_code == 200 and r.json()["result"]["isError"] is True
    assert DRIVE_TOKEN not in r.text


@pytest.mark.parametrize("raw,ctype", [(b"not json", "application/json"), (b"[]", "application/json"),
                                       (b'{"jsonrpc":"2.0","id":9,"result":{}}', "application/json"),
                                       (b"<html>", "text/html"), (b"data: {bad\n\n", "text/event-stream")])
async def test_malformed_drive_answers_are_tool_errors(rig: Any, raw: bytes, ctype: str) -> None:
    rig.drive.body, rig.drive.ctype = raw, ctype
    r = await rig.rpc(rpc_call("lms_tugas"))
    assert r.status_code == 200 and r.json()["result"]["isError"] is True


async def test_oversize_drive_answer(rig_factory: Any) -> None:
    rig = rig_factory(DRIVE_UPSTREAM_MAX_RESPONSE_BYTES="1024")
    rig.drive.body = b'{"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"' + b"x" * 5000 + b'"}]}}'
    r = await rig.rpc(rpc_call("lms_tugas"))
    assert r.json()["result"]["isError"] is True and "xxxx" not in r.text


async def test_drive_timeout_is_tool_error(rig_factory: Any) -> None:
    rig = rig_factory(DRIVE_UPSTREAM_TIMEOUT="1")
    rig.drive.hang = 3
    r = await rig.rpc(rpc_call("lms_tugas"))
    assert r.json()["result"]["isError"] is True


async def test_sse_drive_answer(rig: Any) -> None:
    rig.drive.sse = True
    r = await rig.rpc(rpc_call("lms_status", 11))
    assert r.json()["id"] == 11 and r.json()["result"]["content"][0]["text"] == "ok lms_status"


async def test_drive_jsonrpc_error_forwarded_with_client_id(rig: Any) -> None:
    rig.drive.call_error = {"code": -32602, "message": "bad args"}
    r = await rig.rpc(rpc_call("lms_tugas", "abc"))
    assert r.json() == {"jsonrpc": "2.0", "id": "abc", "error": {"code": -32602, "message": "bad args"}}


async def test_drive_outage_keeps_hindsight_working_and_fast(rig: Any) -> None:
    rig.drive.status = 500
    handler = capture_logs()
    assert names(await rig.rpc(rpc_list())) == HINDSIGHT
    assert any(rec.levelname == "WARNING" for rec in handler.lines)
    for _ in range(5):
        await rig.rpc(rpc_call("lms_tugas"))
    seen = len(rig.drive.calls)
    assert rig.app.state.drive.breaker.allow() is False
    assert names(await rig.rpc(rpc_list())) == HINDSIGHT
    await rig.rpc(rpc_call("lms_tugas"))
    assert len(rig.drive.calls) == seen  # breaker open: no drive traffic
    assert (await rig.rpc(rpc_call("recall", 2, query="q", bank_id="b"))).status_code == 200


async def test_list_hindsight_failure_unchanged(rig: Any) -> None:
    rig.hindsight.override = ("application/json", b"nope")
    assert (await rig.rpc(rpc_list())).status_code == 502


async def test_batch_mixed_preserves_order(rig: Any) -> None:
    batch = [rpc_call("recall", 1, query="q", bank_id="b"), rpc_call("lms_tugas", 2), rpc_list(3),
             rpc_call("lms_status", 4), rpc_call("reflect", 5, query="q", bank_id="b")]
    r = await rig.rpc(batch)
    out = r.json()
    assert [m["id"] for m in out] == [1, 2, 3, 4, 5]
    assert out[1]["result"]["content"][0]["text"] == "ok lms_tugas"
    assert [t["name"] for t in out[2]["result"]["tools"]] == HINDSIGHT + sorted(SNAPSHOT)
    assert rig.hindsight.tool_calls() == ["recall", "reflect"]
    assert len(rig.hindsight.calls) == 1  # one forwarded batch
    assert sorted(rig.drive.tool_calls()) == ["lms_status", "lms_tugas"]


async def test_batch_only_lms(rig: Any) -> None:
    out = (await rig.rpc([rpc_call("lms_tugas", 1), rpc_call("lms_status", 2)])).json()
    assert [m["id"] for m in out] == [1, 2] and rig.hindsight.calls == []


async def test_batch_with_refused_item_is_refused_whole(rig: Any) -> None:
    out = (await rig.rpc([rpc_call("lms_tugas", 1), rpc_call("delete_bank", 2)])).json()
    assert [m["error"]["code"] for m in out] == [-32600, -32602]
    assert rig.drive.calls == [] and rig.hindsight.calls == []


async def test_static_full_policy_has_no_lms(rig: Any) -> None:
    r = await rig.rpc(rpc_list(), token=STATIC)
    assert names(r) == ["list_banks", "recall", "reflect", "retain", "sync_retain", "delete_bank", "clear_memories"]
    assert rig.drive.calls == []
    r = await rig.rpc(rpc_call("lms_tugas"), token=STATIC)
    assert rig.drive.calls == []
    assert rig.hindsight.tool_calls() == ["lms_tugas"]  # legacy: unrestricted keys are not filtered


async def test_static_allowlist_policy_merged(rig_factory: Any) -> None:
    rig = rig_factory(STATIC_KEY_TOOL_POLICY="allowlist")
    assert names(await rig.rpc(rpc_list(), token=STATIC)) == HINDSIGHT + sorted(SNAPSHOT)
    assert (await rig.rpc(rpc_call("lms_tugas", 3), token=STATIC)).json()["id"] == 3
    assert rig.drive.tool_calls() == ["lms_tugas"]


async def test_other_methods_still_refused(rig: Any) -> None:
    r = await rig.rpc({"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {}})
    assert r.json()["error"]["code"] == -32601 and rig.drive.calls == []


async def test_rate_limit_per_principal_and_independent(rig_factory: Any) -> None:
    rig = rig_factory(LMS_RATE_LIMIT_PER_MINUTE="2")
    a, b = rig.token("tok-a", "client-a"), rig.token("tok-b", "client-b")
    for _ in range(2):
        assert (await rig.rpc(rpc_call("lms_tugas"), token=a)).json()["result"]["isError"] is False
    r = await rig.rpc(rpc_call("lms_tugas", 9), token=a)
    out = r.json()
    assert r.status_code == 200 and out["result"]["isError"] is True
    assert out["result"]["content"][0]["text"].startswith("Terlalu banyak permintaan LMS. Coba lagi dalam ")
    assert len(rig.drive.calls) == 2
    ok = await rig.rpc(rpc_call("lms_tugas", 10), token=b)
    assert ok.json()["result"]["isError"] is False
    rig.app.state.clock.now += 61
    assert (await rig.rpc(rpc_call("lms_tugas"), token=a)).json()["result"]["isError"] is False


async def test_live_bucket_is_separate(rig_factory: Any) -> None:
    rig = rig_factory(LMS_TOOL_ALLOWLIST="lms_tugas,lms_nilai", LMS_LIVE_RATE_LIMIT_PER_MINUTE="1")
    assert (await rig.rpc(rpc_call("lms_nilai"))).json()["result"]["isError"] is False
    assert (await rig.rpc(rpc_call("lms_nilai"))).json()["result"]["isError"] is True
    assert (await rig.rpc(rpc_call("lms_tugas"))).json()["result"]["isError"] is False
    rig.drive.pages = [["lms_nilai", "lms_tugas"]]
    rig.app.state.drive._cache = None
    tools = {t["name"]: t for t in body_of(await rig.rpc(rpc_list()))["result"]["tools"] if t["name"].startswith("lms_")}
    assert tools["lms_nilai"]["annotations"] == {"readOnlyHint": True, "openWorldHint": True}


async def test_audit_lines(rig: Any) -> None:
    handler = capture_logs("gateway.audit")
    await rig.rpc(rpc_call("lms_tugas", 1, secret_arg="s3cr3t"))
    await rig.rpc(rpc_call("recall", 2, query="hidden", bank_id="b"))
    evil = 'x"}\nINJECT {"level":"ERROR"} Bearer abc'
    await rig.rpc(rpc_call(evil, 3))
    rows = [r.__dict__ for r in handler.lines]
    assert len(rows) == 3
    assert (rows[0]["upstream"], rows[0]["tool"], rows[0]["result"]) == ("drive", "lms_tugas", "ok")
    assert (rows[1]["upstream"], rows[1]["tool"], rows[1]["result"]) == ("hindsight", "recall", "ok")
    assert rows[2]["tool"].startswith("denied:") and rows[2]["result"] == "denied"
    assert rows[2]["tool_len"] == len(evil) and "INJECT" not in rows[2]["tool"]
    for row in rows:
        assert row["principal"] == "oauth" and len(row["client"]) == 12 and "duration_ms" in row
    blob = json.dumps([{k: str(v) for k, v in r.items()} for r in rows])
    assert "s3cr3t" not in blob and "hidden" not in blob and "tok" not in blob.replace("tool", "")


async def test_audit_limited_and_error(rig_factory: Any) -> None:
    rig = rig_factory(LMS_RATE_LIMIT_PER_MINUTE="1")
    handler = capture_logs("gateway.audit")
    await rig.rpc(rpc_call("lms_tugas"))
    await rig.rpc(rpc_call("lms_tugas"))
    rig.drive.status = 500
    rig.app.state.clock.now += 61
    await rig.rpc(rpc_call("lms_tugas"))
    assert [r.result for r in handler.lines] == ["ok", "limited", "error"]


async def test_rate_limit_error_text_follows_gerbang_lang(rig_factory: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GERBANG_LANG", "en")
    rig = rig_factory(LMS_RATE_LIMIT_PER_MINUTE="1")
    token = rig.token("tok-a", "client-a")
    await rig.rpc(rpc_call("lms_tugas"), token=token)
    out = (await rig.rpc(rpc_call("lms_tugas", 2), token=token)).json()
    assert out["result"]["content"][0]["text"].startswith("Too many LMS requests. Try again in ")
