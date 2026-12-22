import asyncio

import pytest
from sqlalchemy import text

from app.db import Session
from tests.conftest import assert_money, wait_for
from tests.helpers import event_for, get_topup, key, send_webhook, silent_topup, webhook_events


async def test_operator_webhook_credits_topup_without_reconciliation(client, operator):
    topup = (await client.post("/api/topups", json={"amount_cents": 10000}, headers=key())).json()

    async def credited():
        current = await get_topup(client, topup["id"])
        return current if current["status"] == "credited" else None

    current = await wait_for(credited)
    assert current["recovered_by_reconciliation"] is False
    assert [event.result for event in await webhook_events()] == ["credited"]
    await assert_money(10000, 1)


async def test_repeated_event_is_counted_and_changes_nothing(client, operator):
    event = event_for(await silent_topup(client, operator))
    responses = [await send_webhook(client, event) for _ in range(3)]
    assert [(r.status_code, r.json()["result"]) for r in responses] == [(200, "credited")] * 3
    [stored] = await webhook_events()
    assert (stored.result, stored.deliveries_count) == ("credited", 3)
    await assert_money(10000, 1)


async def test_same_operation_with_new_event_id_does_not_double_credit(client, operator):
    topup = await silent_topup(client, operator)
    first = await send_webhook(client, event_for(topup))
    second = await send_webhook(client, event_for(topup))
    assert (first.json()["result"], second.json()["result"]) == ("credited", "already_credited")
    await assert_money(10000, 1)


async def test_concurrent_webhooks_credit_once(client, operator):
    for attempt in range(1, 21):
        topup = await silent_topup(client, operator, 100)
        same = event_for(topup)
        events = [same] * 4 + [event_for(topup) for _ in range(4)]
        responses = await asyncio.gather(*(send_webhook(client, event) for event in events))
        assert {r.status_code for r in responses} == {200}
        await assert_money(100 * attempt, attempt)


async def test_concurrent_credits_of_different_topups_are_all_counted(client, operator):
    for attempt in range(1, 6):
        topups = [await silent_topup(client, operator, 100) for _ in range(10)]
        await asyncio.gather(*(send_webhook(client, event_for(topup)) for topup in topups))
        await assert_money(1000 * attempt, 10 * attempt)


async def test_declined_payment_marks_topup_failed(client, operator):
    topup = await silent_topup(client, operator)
    response = await send_webhook(client, event_for(topup, status="failed"))
    assert (response.status_code, response.json()["result"]) == (200, "marked_failed")
    assert (await get_topup(client, topup["id"]))["status"] == "failed"
    await assert_money(0, 0)


async def test_unknown_operation_is_accepted_without_credit(client):
    for reference in ("00000000-0000-0000-0000-000000000000", "not-a-uuid"):
        event = event_for({"id": reference, "operator_payment_id": None, "amount_cents": 500})
        response = await send_webhook(client, event)
        assert (response.status_code, response.json()["result"]) == (200, "unknown_operation")
    await assert_money(0, 0)


@pytest.mark.parametrize(
    "overrides", [{"amount_cents": 10001}, {"currency": "EUR"}, {"id": "op_other"}]
)
async def test_mismatch_goes_to_review_without_credit(client, operator, overrides):
    topup = await silent_topup(client, operator)
    response = await send_webhook(client, event_for(topup, **overrides))
    assert (response.status_code, response.json()["result"]) == (200, "mismatch")
    assert (await get_topup(client, topup["id"]))["status"] == "needs_review"
    # Даже верное событие после этого ждёт ручного разбора.
    assert (await send_webhook(client, event_for(topup))).json()["result"] == "mismatch"
    await assert_money(0, 0)


@pytest.mark.parametrize("signature", ["", "0" * 64, "подпись".encode()])
async def test_invalid_signature_is_rejected(client, operator, signature):
    topup = await silent_topup(client, operator)
    response = await send_webhook(client, event_for(topup), signature=signature)
    assert response.status_code == 401
    [stored] = await webhook_events()
    assert (stored.result, stored.operator_event_id, stored.payload) == (
        "invalid_signature",
        None,
        None,
    )
    await assert_money(0, 0)


@pytest.mark.parametrize("body", [b"not json", b"[]", b'{"event_id": "evt_1"}'])
async def test_signed_but_malformed_body_is_rejected(client, body):
    assert (await send_webhook(client, body)).status_code == 422
    assert [event.result for event in await webhook_events()] == ["invalid_payload"]


async def test_failed_processing_is_recorded_and_retry_credits(client, operator):
    topup = await silent_topup(client, operator)
    event = event_for(topup)
    async with Session.begin() as session:
        # Держим строку пополнения дольше lock_timeout приложения.
        await session.execute(text("SELECT 1 FROM topups FOR UPDATE"))
        response = await send_webhook(client, event)
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "1"
    assert [stored.result for stored in await webhook_events()] == ["error"]
    await assert_money(0, 0)

    assert (await send_webhook(client, event)).json()["result"] == "credited"
    [stored] = await webhook_events()
    assert (stored.result, stored.deliveries_count) == ("credited", 2)
    await assert_money(10000, 1)
