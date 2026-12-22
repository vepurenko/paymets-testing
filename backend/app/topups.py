import logging
import uuid

import httpx
from fastapi import APIRouter, HTTPException, Response
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from app import operator_client
from app.db import Session
from app.models import DEMO_ACCOUNT_ID, Topup
from app.schemas import IdempotencyKey, TopupIn, TopupOut

log = logging.getLogger("shop.topups")
router = APIRouter(prefix="/api/topups")


async def register_at_operator(topup: Topup) -> None:
    """Создаёт операцию у оператора. Деньги не зачисляет: это делают вебхук и сверка.

    При неясном исходе пополнение остаётся creating: операцию свяжет вебхук или сверка
    по merchant_reference, а повтор запроса не создаст вторую.
    """
    try:
        payment = await operator_client.create_payment(str(topup.id), topup.amount_cents)
        values = {"status": "pending", "operator_payment_id": payment.id}
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        log.warning("topup %s: operator answered HTTP %s", topup.id, code)
        if code >= 500 or code in (408, 429):
            return
        values = {"status": "failed", "status_reason": "rejected_by_operator"}
    except (httpx.HTTPError, ValidationError) as exc:
        log.warning("topup %s: operator call has unknown outcome: %r", topup.id, exc)
        return
    async with Session.begin() as session:
        # Вебхук мог прийти раньше нас, тогда статус уже не creating и трогать его нельзя.
        await session.execute(
            update(Topup).where(Topup.id == topup.id, Topup.status == "creating").values(**values)
        )


@router.post("", status_code=201)
async def create_topup(data: TopupIn, key: IdempotencyKey, response: Response) -> TopupOut:
    async with Session.begin() as session:
        topup = await session.scalar(
            insert(Topup)
            .values(
                id=uuid.uuid4(),
                account_id=DEMO_ACCOUNT_ID,
                idempotency_key=key,
                amount_cents=data.amount_cents,
            )
            .on_conflict_do_nothing(index_elements=["account_id", "idempotency_key"])
            .returning(Topup)
        )
        if topup is None:
            response.status_code = 200
            topup = await session.scalar(
                select(Topup).where(
                    Topup.account_id == DEMO_ACCOUNT_ID, Topup.idempotency_key == key
                )
            )
            if topup.amount_cents != data.amount_cents:
                raise HTTPException(
                    409,
                    {"code": "idempotency_key_reused", "message": "Ключ использован с другой суммой"},
                )
    if topup.status == "creating":
        await register_at_operator(topup)
    return await get_topup(topup.id)


@router.get("/{topup_id}")
async def get_topup(topup_id: uuid.UUID) -> TopupOut:
    async with Session() as session:
        topup = await session.get(Topup, topup_id)
    if topup is None:
        raise HTTPException(404, {"code": "not_found", "message": "Пополнение не найдено"})
    return topup
