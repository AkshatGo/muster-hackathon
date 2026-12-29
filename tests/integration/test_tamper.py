"""An insider edits a past decision. Whatever they recompute, the edit is pinned down."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from muster.api.app import create_app
from muster.api.auth import Authenticator
from muster.api.deps import Runtime
from muster.config import Settings

HEADERS = {"x-muster-workspace": "shield", "x-muster-actor": "judge@example.com"}
RECORDS = "/v1/shield/records"


@pytest_asyncio.fixture
async def client(settings: Settings, runtime: Runtime) -> AsyncIterator[AsyncClient]:
    app = create_app(settings=settings, runtime=runtime)
    app.state.runtime = runtime
    app.state.authenticator = Authenticator(database=runtime.database, settings=settings)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://muster.test", headers=HEADERS
    ) as http:
        yield http
    await app.state.record_desk.aclose()


async def _open(client: AsyncClient) -> dict:
    response = await client.post(RECORDS)
    assert response.status_code == 201, response.text
    return response.json()


async def _tamper(client: AsyncClient, record: dict, row: dict, value: str, cover: str) -> dict:
    response = await client.post(
        f"{RECORDS}/{record['id']}:tamper",
        json={"seq": row["seq"], "value": value, "cover": cover},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_every_kind_of_edit_is_pinned_to_its_record(client: AsyncClient) -> None:
    record = await _open(client)
    assert {row["field"] for row in record["records"]} == {"verdict", "amount", "to"}
    values = {"verdict": "allow", "amount": "45,000", "to": "me@evil.test"}
    for row in record["records"]:
        seq = row["seq"]
        value = values[row["field"]]

        plain = await _tamper(client, record, row, value, "none")
        assert plain["chain"]["ok"] is False
        assert plain["chain"]["seq"] == seq
        assert plain["signed_copy"] == {"signature_valid": True, "first_changed": seq}

        # Its own fingerprint is right again, so the next record is the one that disagrees.
        one = await _tamper(client, record, row, value, "one")
        assert one["chain"]["ok"] is False
        assert one["chain"]["seq"] == seq + 1
        assert one["signed_copy"]["first_changed"] == seq

        # A complete cover-up fools the chain. The copy signed earlier still gives it away.
        everything = await _tamper(client, record, row, value, "all")
        assert everything["chain"]["ok"] is True
        assert everything["recomputed"] == record["entries"] - seq + 1
        assert everything["signed_copy"] == {"signature_valid": True, "first_changed": seq}


async def test_an_edit_reports_what_it_changed(client: AsyncClient) -> None:
    record = await _open(client)
    refund = next(row for row in record["records"] if row["field"] == "amount")
    result = await _tamper(client, record, refund, "9", "none")
    assert (result["was"], result["now"]) == (refund["value"], "9.00")


@pytest.mark.parametrize("value", ["lots", "0", "-5", "NaN", "Infinity", "99999999999"])
async def test_a_bad_amount_is_refused(client: AsyncClient, value: str) -> None:
    record = await _open(client)
    refund = next(row for row in record["records"] if row["field"] == "amount")
    response = await client.post(
        f"{RECORDS}/{record['id']}:tamper", json={"seq": refund["seq"], "value": value}
    )
    assert response.status_code == 409


async def test_no_change_and_no_such_record(client: AsyncClient) -> None:
    record = await _open(client)
    refund = next(row for row in record["records"] if row["field"] == "amount")
    url = f"{RECORDS}/{record['id']}:tamper"
    same = await client.post(url, json={"seq": refund["seq"], "value": refund["value"]})
    assert same.status_code == 409
    assert (await client.post(url, json={"seq": 1, "value": "x"})).status_code == 404
    other = {**HEADERS, "x-muster-workspace": "other"}
    stranger = await client.post(url, json={"seq": refund["seq"], "value": "9"}, headers=other)
    assert stranger.status_code == 404
