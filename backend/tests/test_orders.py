import asyncio

import pytest

from tests.conftest import assert_money, reset_database
from tests.helpers import event_for, key, send_webhook, silent_topup


async def fund(client, operator, amount_cents: int) -> None:
    topup = await silent_topup(client, operator, amount_cents)
    assert (await send_webhook(client, event_for(topup))).json()["result"] == "credited"


async def order(client, amount_cents: int, headers=None):
    return await client.post(
        "/api/orders", json={"amount_cents": amount_cents}, headers=headers or key()
    )


async def test_order_is_paid_from_balance(client, operator):
    await fund(client, operator, 10000)
    response = await order(client, 8000)
    assert (response.status_code, response.json()["status"]) == (201, "paid")
    history = (await client.get("/api/history")).json()
    assert history["balance_cents"] == 2000
    assert [(e["source"], e["amount_cents"]) for e in history["ledger"]] == [
        ("order_payment", -8000),
        ("webhook", 10000),
    ]
    await assert_money(2000, 2)


async def test_two_concurrent_orders_of_80_with_balance_100(client, operator):
    for _ in range(20):
        await reset_database()
        await fund(client, operator, 10000)
        responses = await asyncio.gather(order(client, 8000), order(client, 8000))
        assert [r.status_code for r in responses] == [201, 201]
        orders = sorted((r.json() for r in responses), key=lambda o: o["status"])
        assert [(o["status"], o["reject_reason"]) for o in orders] == [
            ("paid", None),
            ("rejected", "insufficient_funds"),
        ]
        await assert_money(2000, 2)


async def test_many_concurrent_orders_never_overdraw(client, operator):
    await fund(client, operator, 10000)
    responses = await asyncio.gather(*(order(client, 1500) for _ in range(30)))
    statuses = [r.json()["status"] for r in responses]
    assert (statuses.count("paid"), statuses.count("rejected")) == (6, 24)
    await assert_money(1000, 7)


async def test_double_click_pays_once(client, operator):
    await fund(client, operator, 10000)
    headers = key()
    responses = await asyncio.gather(*(order(client, 3000, headers) for _ in range(5)))
    assert sorted(r.status_code for r in responses) == [200, 200, 200, 200, 201]
    assert len({r.json()["id"] for r in responses}) == 1
    reused = await order(client, 4000, headers)
    assert (reused.status_code, reused.json()["detail"]["code"]) == (409, "idempotency_key_reused")
    await assert_money(7000, 2)


async def test_rejected_order_stays_rejected_for_the_same_key(client, operator):
    headers = key()
    assert (await order(client, 5000, headers)).json()["status"] == "rejected"
    await fund(client, operator, 10000)
    repeat = await order(client, 5000, headers)
    assert (repeat.status_code, repeat.json()["status"]) == (200, "rejected")
    assert (await order(client, 5000)).json()["status"] == "paid"
    await assert_money(5000, 2)


async def test_orders_and_credits_together_keep_balance_consistent(client, operator):
    await fund(client, operator, 10000)
    topups = [await silent_topup(client, operator, 1000) for _ in range(15)]
    responses = await asyncio.gather(
        *(send_webhook(client, event_for(topup)) for topup in topups),
        *(order(client, 500) for _ in range(15)),
    )
    assert {r.status_code for r in responses} == {200, 201}
    await assert_money(10000 + 15 * 1000 - 15 * 500, 31)


@pytest.mark.parametrize("amount", [0, -1, 1_000_001, 1.5, "100"])
async def test_invalid_amount_is_rejected(client, amount):
    assert (await order(client, amount)).status_code == 422
