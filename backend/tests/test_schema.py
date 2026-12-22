import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db import Session

INSERT_ENTRY = text(
    "INSERT INTO ledger_entries (account_id, kind, source, ref_id, amount_cents) "
    "VALUES (1, 'topup', :source, 'op_1', :amount)"
)


async def test_health(client):
    response = await client.get("/api/health")
    assert (response.status_code, response.json()) == (200, {"status": "ok"})


@pytest.mark.parametrize(
    "statement", ["UPDATE ledger_entries SET amount_cents = 1", "DELETE FROM ledger_entries"]
)
async def test_ledger_is_append_only(statement):
    async with Session.begin() as session:
        await session.execute(INSERT_ENTRY, {"source": "webhook", "amount": 100})
    with pytest.raises(DBAPIError, match="append-only"):
        async with Session.begin() as session:
            await session.execute(text(statement))


async def test_same_operation_cannot_enter_ledger_twice():
    async with Session.begin() as session:
        await session.execute(INSERT_ENTRY, {"source": "webhook", "amount": 100})
    with pytest.raises(IntegrityError, match="uq_ledger_kind_ref"):
        async with Session.begin() as session:
            await session.execute(INSERT_ENTRY, {"source": "reconciliation", "amount": 100})


async def test_topup_entry_must_be_positive():
    with pytest.raises(IntegrityError):
        async with Session.begin() as session:
            await session.execute(INSERT_ENTRY, {"source": "webhook", "amount": -100})


async def test_balance_cannot_be_negative():
    with pytest.raises(IntegrityError):
        async with Session.begin() as session:
            await session.execute(text("UPDATE accounts SET balance_cents = -1"))
