import hashlib
import hmac
import json
import uuid

from sqlalchemy import select

from app.config import settings
from app.db import Session
from app.models import WebhookEvent


def key() -> dict[str, str]:
    return {"Idempotency-Key": str(uuid.uuid4())}


def event_for(topup: dict, **overrides) -> dict:
    payment = {
        "id": topup["operator_payment_id"] or f"op_{uuid.uuid4()}",
        "merchant_reference": topup["id"],
        "amount_cents": topup["amount_cents"],
        "currency": "USD",
        "status": "succeeded",
        "created_at": "2026-01-01T12:00:00Z",
    }
    return {"event_id": f"evt_{uuid.uuid4()}", "payment": payment | overrides}


async def send_webhook(client, event: dict | bytes, signature: str | bytes | None = None):
    body = event if isinstance(event, bytes) else json.dumps(event).encode()
    if signature is None:
        signature = hmac.new(settings.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    return await client.post(
        "/api/webhooks/operator", content=body, headers={"X-Signature": signature}
    )


async def silent_topup(client, operator, amount_cents: int = 10000) -> dict:
    """Пополнение, вебхук о котором оператор потерял."""
    await operator.put("/admin/settings", json={"webhook_mode": "drop"})
    response = await client.post("/api/topups", json={"amount_cents": amount_cents}, headers=key())
    assert response.status_code == 201, response.text
    return response.json()


async def get_topup(client, topup_id: str) -> dict:
    return (await client.get(f"/api/topups/{topup_id}")).json()


async def webhook_events() -> list[WebhookEvent]:
    async with Session() as session:
        return list(await session.scalars(select(WebhookEvent).order_by(WebhookEvent.id)))
