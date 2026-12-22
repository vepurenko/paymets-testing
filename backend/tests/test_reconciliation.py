import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import func, select, text

from app import operator_client
from app.db import Session
from app.models import Topup
from app.operator_client import PaymentPage
from app.reconciliation import LOCK_KEY, run_reconciliation
from tests.conftest import AppServer, assert_money, wait_for
from tests.helpers import event_for, get_topup, send_webhook, silent_topup, webhook_events


async def reconcile(client) -> dict:
    response = await client.post("/api/reconciliation/runs")
    assert response.status_code == 200, response.text
    return response.json()


async def test_lost_webhook_is_recovered_and_shown(client, operator):
    lost = await silent_topup(client, operator)
    run = await reconcile(client)
    assert (run["status"], run["trigger"], run["recovered_count"]) == ("completed", "manual", 1)
    assert (await get_topup(client, lost["id"]))["recovered_by_reconciliation"] is True
    report = (await client.get("/api/reconciliation")).json()
    assert [topup["id"] for topup in report["recovered_topups"]] == [lost["id"]]
    history = (await client.get("/api/history")).json()
    assert history["balance_cents"] == 10000
    assert [entry["source"] for entry in history["ledger"]] == ["reconciliation"]
    assert (await reconcile(client))["recovered_count"] == 0
    await assert_money(10000, 1)


@pytest.mark.parametrize("new_event_id", [False, True])
async def test_late_webhook_after_reconciliation_does_not_double_credit(
    client, operator, new_event_id
):
    lost = await silent_topup(client, operator)
    await reconcile(client)
    resent = await operator.post(
        f"/admin/payments/{lost['operator_payment_id']}/resend",
        json={"new_event_id": new_event_id},
    )
    assert resent.status_code == 202
    events = await wait_for(webhook_events)
    assert [event.result for event in events] == ["already_credited"]
    assert (await get_topup(client, lost["id"]))["recovered_by_reconciliation"] is True
    await assert_money(10000, 1)


async def test_topup_credited_by_webhook_is_not_marked_recovered(client, operator):
    topup = await silent_topup(client, operator)
    await send_webhook(client, event_for(topup))
    assert (await reconcile(client))["recovered_count"] == 0
    assert (await get_topup(client, topup["id"]))["recovered_by_reconciliation"] is False
    await assert_money(10000, 1)


async def test_webhook_and_reconciliation_together_credit_once(client, operator):
    for attempt in range(1, 21):
        topup = await silent_topup(client, operator, 100)
        responses = await asyncio.gather(
            client.post("/api/reconciliation/runs"),
            send_webhook(client, event_for(topup)),
            client.post("/api/reconciliation/runs"),
            send_webhook(client, event_for(topup)),
        )
        assert {r.status_code for r in responses} <= {200, 409}
        await assert_money(100 * attempt, attempt)


async def test_only_one_reconciliation_runs_at_a_time(client):
    async with Session() as session:
        await session.execute(select(func.pg_advisory_lock(LOCK_KEY)))
        busy = await client.post("/api/reconciliation/runs")
        assert (busy.status_code, busy.json()["detail"]["code"]) == (
            409,
            "reconciliation_in_progress",
        )
        await session.execute(select(func.pg_advisory_unlock(LOCK_KEY)))
    # Оба процесса могут взять блокировку снова: она не осталась на соединении из пула.
    for _ in range(4):
        await reconcile(client)


async def test_all_pages_are_processed(client, operator):
    await operator.put("/admin/settings", json={"webhook_mode": "drop"})
    for _ in range(5):
        await asyncio.gather(*(silent_topup(client, operator, 100) for _ in range(21)))
    run = await reconcile(client)
    assert (run["recovered_count"], run["errors_count"]) == (105, 0)
    await assert_money(10500, 105)


async def test_crash_in_the_middle_is_finished_by_next_run(client, operator):
    first = await silent_topup(client, operator, 100)
    second = await silent_topup(client, operator, 200)
    doomed = AppServer()
    await asyncio.to_thread(doomed.start)
    async with doomed.client() as http, Session() as session:
        # Строка второго пополнения занята: сверка зачислит первое и остановится на втором.
        await session.execute(
            text("SELECT 1 FROM topups WHERE id = :id FOR UPDATE"), {"id": second["id"]}
        )
        interrupted = asyncio.create_task(http.post("/api/reconciliation/runs"))

        async def first_credited():
            return (await get_topup(client, first["id"]))["status"] == "credited"

        await wait_for(first_credited)
        await asyncio.to_thread(doomed.kill)
        with pytest.raises(httpx.TransportError):
            await interrupted
    await assert_money(100, 1)

    run = await reconcile(client)
    assert (run["status"], run["recovered_count"]) == ("completed", 1)
    report = (await client.get("/api/reconciliation")).json()
    assert [r["status"] for r in report["runs"]] == ["completed", "interrupted"]
    await assert_money(300, 2)


async def test_error_on_one_operation_does_not_stop_the_rest(client, operator):
    stuck = await silent_topup(client, operator, 100)
    await silent_topup(client, operator, 200)
    async with Session() as session:
        await session.execute(
            text("SELECT 1 FROM topups WHERE id = :id FOR UPDATE"), {"id": stuck["id"]}
        )
        run = await reconcile(client)
    assert (run["status"], run["recovered_count"], run["errors_count"]) == ("completed", 1, 1)
    await assert_money(200, 1)
    assert (await reconcile(client))["recovered_count"] == 1
    await assert_money(300, 2)


async def test_unavailable_operator_fails_the_run(monkeypatch):
    async def refuse(*args):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(operator_client, "list_payments", refuse)
    run = await run_reconciliation("timer")
    assert (run.status, run.trigger) == ("failed", "timer")
    assert "refused" in run.error


async def add_topup(age: timedelta) -> uuid.UUID:
    async with Session.begin() as session:
        topup = Topup(
            account_id=1,
            idempotency_key=uuid.uuid4(),
            amount_cents=500,
            created_at=datetime.now(timezone.utc) - age,
        )
        session.add(topup)
    return topup.id


async def test_topup_never_created_at_operator_is_closed(client, monkeypatch):
    old, recent = await add_topup(timedelta(minutes=6)), await add_topup(timedelta(minutes=4))
    await reconcile(client)
    closed = await get_topup(client, old)
    assert (closed["status"], closed["status_reason"]) == ("failed", "not_found_at_operator")
    assert (await get_topup(client, recent))["status"] == "creating"
    # Если деньги всё-таки пришли, пополнение зачисляется.
    assert (await send_webhook(client, event_for(closed))).json()["result"] == "credited"
    await assert_money(500, 1)


async def test_creating_topup_is_not_closed_when_run_had_errors(client, operator):
    stuck = await silent_topup(client, operator, 100)
    old = await add_topup(timedelta(minutes=6))
    async with Session() as session:
        await session.execute(
            text("SELECT 1 FROM topups WHERE id = :id FOR UPDATE"), {"id": stuck["id"]}
        )
        assert (await reconcile(client))["errors_count"] == 1
    assert (await get_topup(client, old))["status"] == "creating"


async def test_window_covers_downtime_since_last_clean_run(monkeypatch):
    windows = []

    async def empty_page(created_from, after):
        windows.append(datetime.now(timezone.utc) - created_from)
        return PaymentPage(items=[], next_after=None)

    monkeypatch.setattr(operator_client, "list_payments", empty_page)
    # Открытых пополнений нет, но с последней чистой сверки прошло 3 дня.
    async with Session.begin() as session:
        await session.execute(
            text(
                "INSERT INTO reconciliation_runs (trigger, status, started_at, errors_count) VALUES "
                "('timer', 'completed', now() - interval '3 days', 0), "
                "('timer', 'completed', now() - interval '2 days', 1), "
                "('timer', 'failed', now() - interval '2 days', 0)"
            )
        )
    await run_reconciliation("timer")
    assert [window.days for window in windows] == [3]


async def test_window_covers_oldest_open_topup(monkeypatch):
    windows = []

    async def empty_page(created_from, after):
        windows.append(datetime.now(timezone.utc) - created_from)
        return PaymentPage(items=[], next_after=None)

    monkeypatch.setattr(operator_client, "list_payments", empty_page)
    await run_reconciliation("timer")
    await add_topup(timedelta(days=10))
    await run_reconciliation("timer")
    assert [window.days for window in windows] == [1, 10]
