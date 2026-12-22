from datetime import datetime

import httpx
from pydantic import BaseModel, StrictInt

from app.config import settings

http = httpx.AsyncClient(base_url=settings.operator_url, timeout=5)


class OperatorPayment(BaseModel):
    """Операция оператора: одинаковая в вебхуке, списке и ответе на создание."""

    id: str
    merchant_reference: str
    amount_cents: StrictInt
    currency: str
    status: str
    created_at: datetime


class PaymentPage(BaseModel):
    items: list[OperatorPayment]
    next_after: int | None


async def create_payment(merchant_reference: str, amount_cents: int) -> OperatorPayment:
    response = await http.post(
        "/payments",
        json={
            "merchant_reference": merchant_reference,
            "amount_cents": amount_cents,
            "currency": "USD",
            "callback_url": settings.webhook_callback_url,
        },
    )
    response.raise_for_status()
    return OperatorPayment.model_validate_json(response.content)


async def list_payments(created_from: datetime, after: int) -> PaymentPage:
    response = await http.get(
        "/payments", params={"created_from": created_from.isoformat(), "after": after}
    )
    response.raise_for_status()
    return PaymentPage.model_validate_json(response.content)
