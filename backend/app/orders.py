from fastapi import APIRouter, Response

from app.db import Session
from app.ledger import pay_order
from app.models import DEMO_ACCOUNT_ID
from app.schemas import IdempotencyKey, OrderIn, OrderOut, key_reused

router = APIRouter(prefix="/api/orders")


@router.post("", status_code=201)
async def create_order(data: OrderIn, key: IdempotencyKey, response: Response) -> OrderOut:
    async with Session.begin() as session:
        order, created = await pay_order(session, DEMO_ACCOUNT_ID, key, data.amount_cents)
    if order.amount_cents != data.amount_cents:
        raise key_reused()
    if not created:
        response.status_code = 200
    return order
