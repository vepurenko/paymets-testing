from fastapi import APIRouter
from sqlalchemy import select

from app.db import Session
from app.models import DEMO_ACCOUNT_ID, Account, LedgerEntry, Order, Topup
from app.schemas import HistoryOut

router = APIRouter()
LIMIT = 50


@router.get("/api/history")
async def get_history() -> HistoryOut:
    async with Session() as session:
        # Один снимок на все запросы, иначе баланс может разойтись с показанным журналом.
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})

        async def latest(model, order_column):
            rows = await session.scalars(
                select(model)
                .where(model.account_id == DEMO_ACCOUNT_ID)
                .order_by(order_column.desc())
                .limit(LIMIT)
            )
            return rows.all()

        account = await session.get_one(Account, DEMO_ACCOUNT_ID)
        return HistoryOut(
            balance_cents=account.balance_cents,
            topups=await latest(Topup, Topup.created_at),
            orders=await latest(Order, Order.created_at),
            ledger=await latest(LedgerEntry, LedgerEntry.id),
        )
