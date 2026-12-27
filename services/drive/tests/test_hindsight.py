from __future__ import annotations

import json

import httpx
import pytest

from app.hindsight import HindsightClient, HindsightError, HindsightTransientError
from tests.mock_hindsight import API_KEY, BASE_URL, MockHindsight

pytestmark = pytest.mark.anyio


@pytest.fixture
def hs() -> MockHindsight:
    return MockHindsight()


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
async def client(hs: MockHindsight, sleeps: list[float]):
    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    c = HindsightClient(
        BASE_URL,
        API_KEY,
        max_retries=3,
        backoff_base=2.0,
        backoff_max=60.0,
        sleep=fake_sleep,
        transport=hs.transport,
    )
    yield c
    await c.aclose()


async def retain(client: HindsightClient, **overrides):
    args = {
        "bank_id": "notes",
        "document_id": "drive:notes/kuliah.md",
        "content": "isi catatan",
        "tags": ["drive", "notes"],
        "context": "Dokumen dari Gerbang Drive: notes/kuliah.md",
        "timestamp": "2026-12-22T00:00:00Z",
        "metadata": {"source": "gerbang-drive"},
    }
    args.update(overrides)
    return await client.retain(**args)


async def test_retain_request_shape(client: HindsightClient, hs: MockHindsight) -> None:
    result = await retain(client)
    assert result["success"] is True
    (request,) = hs.requests
    assert request.method == "POST"
    assert request.url.raw_path == b"/v1/default/banks/notes/memories"
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    body = json.loads(request.content)
    assert body["async"] is True
    (item,) = body["items"]
    assert item == {
        "content": "isi catatan",
        "document_id": "drive:notes/kuliah.md",
        "context": "Dokumen dari Gerbang Drive: notes/kuliah.md",
        "tags": ["drive", "notes"],
        "update_mode": "replace",
        "timestamp": "2026-12-22T00:00:00Z",
        "metadata": {"source": "gerbang-drive"},
    }


async def test_seed_tag_and_personal_bank_are_refused(client: HindsightClient, hs: MockHindsight) -> None:
    await retain(client, tags=["drive", "seed", "notes"])
    assert json.loads(hs.requests[0].content)["items"][0]["tags"] == ["drive", "notes"]
    with pytest.raises(HindsightError):
        await retain(client, bank_id="personal")
    assert len(hs.requests) == 1


async def test_delete_url_encodes_document_id(client: HindsightClient, hs: MockHindsight) -> None:
    await retain(client, document_id="drive:notes/sub dir/a b.md")
    assert await client.delete_document(bank_id="notes", document_id="drive:notes/sub dir/a b.md")
    request = hs.deletes[0]
    assert request.url.raw_path == b"/v1/default/banks/notes/documents/drive%3Anotes%2Fsub%20dir%2Fa%20b.md"
    assert hs.documents == {}


async def test_delete_missing_document_is_not_an_error(client: HindsightClient, sleeps: list[float]) -> None:
    assert await client.delete_document(bank_id="notes", document_id="drive:gone.md") is False
    assert sleeps == []


async def test_429_backoff_honours_retry_after(
    client: HindsightClient, hs: MockHindsight, sleeps: list[float]
) -> None:
    hs.script = [(429, {"Retry-After": "7"}), 429, 503]
    result = await retain(client)
    assert result["success"] is True
    assert len(hs.requests) == 4
    assert sleeps == [7.0, 4.0, 8.0]  # max(2*2^0, 7), 2*2^1, 2*2^2


async def test_backoff_is_capped(hs: MockHindsight, sleeps: list[float]) -> None:
    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    client = HindsightClient(
        BASE_URL, API_KEY, max_retries=5, backoff_base=10, backoff_max=30, sleep=fake_sleep,
        transport=hs.transport,
    )
    hs.script = [500, 500, 500, 500, (429, {"Retry-After": "999"})]
    await retain(client)
    await client.aclose()
    assert sleeps == [10, 20, 30, 30, 30]


async def test_retries_exhausted_raise_transient_error(
    client: HindsightClient, hs: MockHindsight, sleeps: list[float]
) -> None:
    hs.script = [502, 502, 502, 502]
    with pytest.raises(HindsightTransientError, match="HTTP 502"):
        await retain(client)
    assert len(hs.requests) == 4
    assert sleeps == [2.0, 4.0, 8.0]


async def test_network_errors_are_retried(
    client: HindsightClient, hs: MockHindsight, sleeps: list[float]
) -> None:
    hs.script = [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")]
    await retain(client)
    assert len(hs.requests) == 3 and sleeps == [2.0, 4.0]


async def test_client_errors_are_not_retried(
    client: HindsightClient, hs: MockHindsight, sleeps: list[float]
) -> None:
    hs.script = [422]
    with pytest.raises(HindsightError) as excinfo:
        await retain(client)
    assert not isinstance(excinfo.value, HindsightTransientError)
    assert excinfo.value.status == 422
    assert len(hs.requests) == 1 and sleeps == []


async def test_error_messages_do_not_leak_the_api_key(client: HindsightClient, hs: MockHindsight) -> None:
    hs.script = [500, 500, 500, 500]
    with pytest.raises(HindsightTransientError) as excinfo:
        await retain(client)
    assert API_KEY not in str(excinfo.value)
