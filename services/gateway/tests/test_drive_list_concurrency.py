"""Concurrent drive tools/list, the list timeout, and breaker half-open behavior."""
from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from gateway import drive_route
from gateway.config import ConfigError
from gateway.drive_upstream import DriveUnavailable
from tests.conftest import Clock
from tests.drive_helpers import body_of, rig, rig_factory, rpc_call, rpc_list  # noqa: F401
from tests.drive_mock import SNAPSHOT, DriveMock
from tests.test_drive_proxy import HINDSIGHT, names
from tests.test_drive_units import settings_for, upstream_for

REPO = Path(__file__).resolve().parent.parent


def pending_list_tasks() -> list[asyncio.Task[Any]]:
    return [t for t in asyncio.all_tasks() if getattr(t.get_coro(), "__name__", "") == "lms_tools"]


# ---- config ----
def test_list_timeout_default_and_bounds(tmp_path: Path) -> None:
    assert settings_for(tmp_path).drive_list_timeout == 5
    assert settings_for(tmp_path, DRIVE_LIST_TIMEOUT="1").drive_list_timeout == 1
    assert settings_for(tmp_path, DRIVE_LIST_TIMEOUT="60").drive_list_timeout == 60
    for bad in ("0", "61", "x", "-3"):
        with pytest.raises(ConfigError) as exc:
            settings_for(tmp_path, DRIVE_LIST_TIMEOUT=bad)
        assert exc.value.name == "DRIVE_LIST_TIMEOUT"


def test_list_timeout_documented_everywhere() -> None:
    for rel in (".env.example", "docker-compose.yml", "docs/reference/configuration.md"):
        assert "DRIVE_LIST_TIMEOUT" in (REPO / rel).read_text(), rel


# ---- latency ----
async def test_list_runs_concurrently_with_hindsight(rig: Any) -> None:
    rig.hindsight.delay = 0.3
    rig.drive.hang = 0.3
    started = time.monotonic()
    r = await rig.rpc(rpc_list())
    elapsed = time.monotonic() - started
    assert names(r) == HINDSIGHT + sorted(SNAPSHOT)  # same deterministic order
    assert elapsed < 0.55  # the sum would be 0.6 s or more (drive needs a few requests only when paged)
    assert pending_list_tasks() == []


async def test_stuck_drive_list_returns_within_list_timeout(rig: Any) -> None:
    drive = rig.app.state.drive
    drive.settings = replace(drive.settings, drive_list_timeout=0.2)
    rig.drive.hang = 30
    started = time.monotonic()
    r = await rig.rpc(rpc_list())
    assert time.monotonic() - started < 1.5
    assert names(r) == HINDSIGHT
    assert drive.breaker._failures == 1  # counted exactly like any other drive failure
    assert pending_list_tasks() == []


async def test_stuck_list_waiting_for_a_slot_is_bounded_too(tmp_path: Path, clock: Clock) -> None:
    mock = DriveMock()
    mock.hang = 30
    up = upstream_for(tmp_path, mock, clock, DRIVE_UPSTREAM_MAX_CONCURRENCY="1")
    up.settings = replace(up.settings, drive_list_timeout=0.2)
    busy = asyncio.create_task(up.call_tool("lms_tugas", {}))  # holds the only slot
    await asyncio.sleep(0.05)
    started = time.monotonic()
    with pytest.raises(DriveUnavailable):
        await up.list_tools()
    assert time.monotonic() - started < 1
    busy.cancel()
    await asyncio.gather(busy, return_exceptions=True)


async def test_drive_failure_counts_toward_breaker_and_keeps_hindsight_list(rig_factory: Any) -> None:
    rig = rig_factory(DRIVE_UPSTREAM_BREAKER_FAILURES="2")
    rig.drive.status = 500
    assert names(await rig.rpc(rpc_list())) == HINDSIGHT
    assert names(await rig.rpc(rpc_list())) == HINDSIGHT
    seen = len(rig.drive.calls)
    assert rig.app.state.drive.breaker.allow() is False
    assert names(await rig.rpc(rpc_list())) == HINDSIGHT
    assert len(rig.drive.calls) == seen


# ---- cache and cleanup ----
async def test_cache_hit_starts_no_task_and_no_drive_request(rig: Any) -> None:
    await rig.rpc(rpc_list())
    seen = len(rig.drive.calls)
    pending = drive_route.start_lms_tools(SimpleNamespace(app=rig.app))
    assert isinstance(pending, list) and [t["name"] for t in pending] == sorted(SNAPSHOT)
    assert names(await rig.rpc(rpc_list())) == HINDSIGHT + sorted(SNAPSHOT)
    assert len(rig.drive.calls) == seen


async def test_cache_miss_starts_a_task_that_can_be_settled(rig: Any) -> None:
    rig.drive.hang = 5
    pending = drive_route.start_lms_tools(SimpleNamespace(app=rig.app))
    assert isinstance(pending, asyncio.Task)
    await asyncio.sleep(0.05)
    await drive_route.settle(pending)
    assert pending.cancelled() and pending_list_tasks() == []


@pytest.mark.parametrize("status", [500, 401, 403])
async def test_hindsight_failure_cancels_drive_task(rig: Any, status: int) -> None:
    rig.drive.hang = 5
    rig.hindsight.status = status
    started = time.monotonic()
    r = await rig.rpc(rpc_list())
    assert time.monotonic() - started < 1  # does not wait for the drive
    assert r.status_code >= 400
    assert pending_list_tasks() == []


async def test_hindsight_unreachable_cancels_drive_task(rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    rig.drive.hang = 5

    async def boom(*a: Any, **k: Any) -> Any:
        raise httpx.ConnectError("down")

    monkeypatch.setattr(rig.app.state.upstream, "send", boom)
    assert (await rig.rpc(rpc_list())).status_code == 502
    assert pending_list_tasks() == []


async def test_cancelled_request_cancels_drive_task(rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A handler cancelled while Hindsight is pending (client left) must not leave the drive task behind."""
    from gateway import proxy

    rig.drive.hang = 5

    async def never(*a: Any, **k: Any) -> Any:
        await asyncio.sleep(30)

    monkeypatch.setattr(proxy, "_forward", never)
    request = SimpleNamespace(app=rig.app)
    task = asyncio.create_task(proxy._forward_with_lms(request, b"", [rpc_list()], True))  # type: ignore[arg-type]
    await asyncio.sleep(0.2)
    assert pending_list_tasks()  # the drive list is in flight
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert pending_list_tasks() == []


# ---- half-open breaker ----
async def test_half_open_lets_one_probe_through(tmp_path: Path, clock: Clock) -> None:
    mock = DriveMock()
    mock.status = 500
    up = upstream_for(tmp_path, mock, clock, DRIVE_UPSTREAM_BREAKER_FAILURES="1", DRIVE_UPSTREAM_BREAKER_SECONDS="30")
    with pytest.raises(DriveUnavailable):
        await up.list_tools()
    assert len(mock.calls) == 1
    mock.status, mock.hang = 200, 0.2
    clock.now += 31  # cooldown over: half-open
    results = await asyncio.gather(*(up.list_tools() for _ in range(6)), return_exceptions=True)
    ok = [r for r in results if isinstance(r, list)]
    refused = [r for r in results if isinstance(r, DriveUnavailable)]
    assert len(ok) == 1 and len(refused) == 5
    assert len(mock.calls) == 2  # exactly one probe request reached the drive
    assert up.breaker.allow() is True  # the probe succeeded and closed the breaker


async def test_half_open_failed_probe_reopens(tmp_path: Path, clock: Clock) -> None:
    mock = DriveMock()
    mock.status = 500
    up = upstream_for(tmp_path, mock, clock, DRIVE_UPSTREAM_BREAKER_FAILURES="1", DRIVE_UPSTREAM_BREAKER_SECONDS="30")
    with pytest.raises(DriveUnavailable):
        await up.call_tool("lms_tugas", {})
    clock.now += 31
    mock.hang = 0.1
    results = await asyncio.gather(*(up.call_tool("lms_tugas", {}) for _ in range(4)), return_exceptions=True)
    assert all(isinstance(r, DriveUnavailable) for r in results)
    assert len(mock.calls) == 2
    assert up.breaker.allow() is False  # re-opened for another cooldown


async def test_half_open_concurrent_tool_calls_via_gateway(rig_factory: Any, clock: Clock) -> None:
    rig = rig_factory(DRIVE_UPSTREAM_BREAKER_FAILURES="1", DRIVE_UPSTREAM_BREAKER_SECONDS="30")
    rig.drive.status = 500
    await rig.rpc(rpc_call("lms_tugas", 1))
    assert len(rig.drive.calls) == 1
    rig.drive.status, rig.drive.hang = 200, 0.2
    clock.now += 31
    resps = await asyncio.gather(*(rig.rpc(rpc_call("lms_tugas", i)) for i in range(2, 6)))
    texts = [r.json()["result"]["content"][0]["text"] for r in resps]
    assert sum(t == "ok lms_tugas" for t in texts) == 1
    assert sum("tidak tersedia" in t for t in texts) == 3
    assert len(rig.drive.calls) == 2


async def test_half_open_concurrent_tools_list_via_gateway(rig_factory: Any, clock: Clock) -> None:
    rig = rig_factory(DRIVE_UPSTREAM_BREAKER_FAILURES="1", DRIVE_UPSTREAM_BREAKER_SECONDS="30")
    rig.drive.status = 500
    assert names(await rig.rpc(rpc_list())) == HINDSIGHT
    rig.drive.status, rig.drive.hang = 200, 0.2
    clock.now += 31
    resps = await asyncio.gather(*(rig.rpc(rpc_list(i)) for i in range(1, 5)))
    with_lms = [names(r) for r in resps if len(names(r)) > len(HINDSIGHT)]
    assert len(with_lms) == 1 and with_lms[0] == HINDSIGHT + sorted(SNAPSHOT)
    assert all(names(r) == HINDSIGHT for r in resps if len(names(r)) == len(HINDSIGHT))
    assert len(rig.drive.calls) == 2


# ---- mixed batch with a failing Hindsight ----
@pytest.mark.parametrize("status", [500, 401, 403])
async def test_mixed_batch_with_failing_hindsight_is_not_answered_by_drive(rig: Any, status: int) -> None:
    rig.hindsight.status = status
    batch = [rpc_call("recall", 1, query="q", bank_id="b"), rpc_call("lms_tugas", 2)]
    r = await rig.rpc(batch)
    assert r.status_code == (502 if status in (401, 403) else status)
    assert rig.drive.calls == []
    assert "result" not in (r.text or "")


async def test_mixed_batch_ok_keeps_order(rig: Any) -> None:
    batch = [rpc_call("lms_tugas", 1), rpc_call("recall", 2, query="q", bank_id="b"), rpc_list(3)]
    out = body_of(await rig.rpc(batch))
    assert [m["id"] for m in out] == [1, 2, 3]
    assert [t["name"] for t in out[2]["result"]["tools"]] == HINDSIGHT + sorted(SNAPSHOT)
