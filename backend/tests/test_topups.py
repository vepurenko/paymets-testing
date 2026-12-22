import asyncio
import json
import re

import pytest

from tests.conftest import AppServer, assert_money, wait_for
from tests.helpers import event_for, get_topup, key, send_webhook


@pytest.fixture(scope="module")
async def broken_operator():
    """Оператор, который отвечает так, как задал тест; None — обрыв соединения без ответа."""

    class Stub:
        code = None
        before_reply = None

    async def handle(reader, writer):
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        length = int(re.search(r"(?i)content-length: (\d+)", head)[1])
        request = json.loads(await reader.readexactly(length))
        payment = event_for(request | {"id": request["merchant_reference"], "operator_payment_id": None})
        if Stub.before_reply:
            await Stub.before_reply(payment)
        if Stub.code is not None:
            body = json.dumps(payment["payment"]).encode()
            writer.write(
                f"HTTP/1.1 {Stub.code} X\r\nContent-Length: {len(body)}\r\n"
                "Connection: close\r\n\r\n".encode() + body
            )
            await writer.drain()
        writer.close()

    listener = await asyncio.start_server(handle, "127.0.0.1", 0)
    Stub.url = f"http://127.0.0.1:{listener.sockets[0].getsockname()[1]}"
    yield Stub
    listener.close()


@pytest.fixture(scope="module")
async def isolated(broken_operator):
    """Приложение, подключённое к сломанному оператору."""
    app_server = AppServer(operator_url=broken_operator.url)
    await asyncio.to_thread(app_server.start)
    async with app_server.client() as http:
        yield http
    app_server.kill()


async def create(client, headers=None):
    return await client.post(
        "/api/topups", json={"amount_cents": 10000}, headers=headers or key()
    )


async def test_double_click_creates_one_topup(client, operator):
    headers = key()
    responses = await asyncio.gather(*(create(client, headers) for _ in range(5)))
    assert sorted(r.status_code for r in responses) == [200, 200, 200, 200, 201]
    assert len({r.json()["id"] for r in responses}) == 1
    other = await client.post("/api/topups", json={"amount_cents": 20000}, headers=headers)
    assert (other.status_code, other.json()["detail"]["code"]) == (409, "idempotency_key_reused")

    async def credited():
        current = await get_topup(client, responses[0].json()["id"])
        return current["status"] == "credited"

    await wait_for(credited)
    await assert_money(10000, 1)


@pytest.mark.parametrize("amount", [0, -100, 99, 1_000_001, 100.5, "100", True, None])
async def test_invalid_amount_is_rejected(client, amount):
    response = await client.post("/api/topups", json={"amount_cents": amount}, headers=key())
    assert response.status_code == 422


async def test_missing_key_and_unknown_topup(client):
    assert (await client.post("/api/topups", json={"amount_cents": 100})).status_code == 422
    missing = await client.get("/api/topups/00000000-0000-0000-0000-000000000000")
    assert missing.status_code == 404


@pytest.mark.parametrize("code", [None, 500, 429])
async def test_unknown_outcome_keeps_topup_open_until_webhook(isolated, broken_operator, code):
    broken_operator.code, broken_operator.before_reply = code, None
    response = await create(isolated)
    topup = response.json()
    assert (response.status_code, topup["status"]) == (201, "creating")
    assert (await send_webhook(isolated, event_for(topup))).json()["result"] == "credited"
    await assert_money(10000, 1)


async def test_retry_after_unknown_outcome_registers_the_same_topup(isolated, broken_operator):
    broken_operator.code, broken_operator.before_reply = None, None
    headers = key()
    first = await create(isolated, headers)
    broken_operator.code = 201
    second = await create(isolated, headers)
    assert (first.json()["status"], second.json()["status"]) == ("creating", "pending")
    assert (second.status_code, second.json()["id"]) == (200, first.json()["id"])


async def test_operator_refusal_fails_topup(isolated, broken_operator):
    broken_operator.code, broken_operator.before_reply = 422, None
    topup = (await create(isolated)).json()
    assert (topup["status"], topup["status_reason"]) == ("failed", "rejected_by_operator")
    await assert_money(0, 0)


async def test_webhook_before_operator_reply_is_not_overwritten(isolated, broken_operator):
    async def webhook_first(event):
        response = await send_webhook(isolated, event)
        assert response.json()["result"] == "credited"

    broken_operator.code, broken_operator.before_reply = 201, webhook_first
    topup = (await create(isolated)).json()
    assert topup["status"] == "credited"
    await assert_money(10000, 1)


async def test_webhook_sent_while_api_is_down_arrives_after_restart(operator):
    app_server = AppServer()
    await asyncio.to_thread(app_server.start)
    try:
        await operator.put("/admin/settings", json={"webhook_mode": "delay", "delay_seconds": 1})
        async with app_server.client() as http:
            topup = (await create(http)).json()
            app_server.kill()
            await asyncio.sleep(1.5)  # первая доставка приходится на выключенный API
            await asyncio.to_thread(app_server.start)

            async def credited():
                return (await get_topup(http, topup["id"]))["status"] == "credited"

            await wait_for(credited)
        await assert_money(10000, 1)
    finally:
        app_server.kill()
