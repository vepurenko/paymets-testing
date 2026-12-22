import hashlib
import hmac
import json
import logging
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, update
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.db import Session
from app.ledger import apply_operation
from app.models import WebhookEvent
from app.operator_client import OperatorPayment

log = logging.getLogger("shop.webhooks")
router = APIRouter()


class WebhookPayload(BaseModel):
    event_id: str = Field(min_length=1)
    payment: OperatorPayment


def signature_is_valid(body: bytes, signature: str) -> bool:
    expected = hmac.new(settings.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    # Сравниваем байты: compare_digest не принимает строки с символами вне ASCII.
    return hmac.compare_digest(expected.encode(), signature.encode("latin-1"))


async def reject(status_code: int, result: str) -> HTTPException:
    """Записывает отклонённый вебхук без id и содержимого: доверять им нельзя."""
    async with Session.begin() as session:
        session.add(WebhookEvent(result=result))
    log.warning("webhook rejected: %s", result)
    return HTTPException(status_code, {"code": result, "message": "Вебхук отклонён"})


@router.post("/api/webhooks/operator")
async def operator_webhook(
    request: Request, x_signature: Annotated[str, Header()] = ""
) -> dict[str, str]:
    body = await request.body()
    if not signature_is_valid(body, x_signature):
        raise await reject(401, "invalid_signature")
    try:
        payload = WebhookPayload.model_validate_json(body)
    except ValidationError:
        raise await reject(422, "invalid_payload") from None

    # До обращения к базе: если она недоступна, след вебхука остаётся хотя бы в логе.
    log.info("webhook %s for %s received", payload.event_id, payload.payment.id)
    failure = None
    async with Session.begin() as session:
        # Одновременный повтор ждёт здесь, пока первая доставка не закоммитит результат.
        event_pk, result = (
            await session.execute(
                insert(WebhookEvent)
                .values(
                    operator_event_id=payload.event_id,
                    operator_payment_id=payload.payment.id,
                    payload=json.loads(body),
                    result="error",
                )
                .on_conflict_do_update(
                    index_elements=["operator_event_id"],
                    set_={
                        "deliveries_count": WebhookEvent.deliveries_count + 1,
                        "last_received_at": func.now(),
                    },
                )
                .returning(WebhookEvent.id, WebhookEvent.result)
            )
        ).one()
        if result == "error":
            try:
                async with session.begin_nested():
                    result = await apply_operation(session, payload.payment, "webhook")
            except Exception as exc:
                if getattr(exc, "connection_invalidated", False):
                    raise  # соединения нет, коммитить событие негде
                failure = exc  # событие останется с result='error', повтор обработает его заново
            else:
                await session.execute(
                    update(WebhookEvent).where(WebhookEvent.id == event_pk).values(result=result)
                )
    if failure:
        raise failure
    log.info("webhook %s for %s: %s", payload.event_id, payload.payment.id, result)
    return {"result": result}
