"""Мок платёжного оператора: операции, список для сверки и доставка подписанных вебхуков."""

import asyncio
import hashlib
import hmac
import json
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

import httpx
from fastapi import FastAPI, HTTPException, Query, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, StrictInt
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Identity, Index, Text
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("operator")

RETRY_DELAYS = [1, 2, 4, 8, 16, 32]
MAX_PARALLEL_DELIVERIES = 20
DELIVERY_TIMEOUT = 5
# Дольше таймаута отправки: после рестарта мока недоставленное уйдёт снова через это время.
CLAIM_SECONDS = 15


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")
    operator_database_url: str
    webhook_secret: str = Field(min_length=1)


config = Config()
engine = create_async_engine(
    config.operator_database_url, pool_size=5, max_overflow=5, pool_pre_ping=True
)
Session = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    type_annotation_map = {int: BigInteger, str: Text, datetime: DateTime(timezone=True)}


class Payment(Base):
    __tablename__ = "payments"
    id: Mapped[str] = mapped_column(primary_key=True)
    seq: Mapped[int] = mapped_column(Identity(always=True), unique=True)
    merchant_reference: Mapped[str] = mapped_column(unique=True)
    callback_url: Mapped[str]
    amount_cents: Mapped[int] = mapped_column(CheckConstraint("amount_cents > 0"))
    currency: Mapped[str]
    status: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), index=True)


class Delivery(Base):
    __tablename__ = "webhook_deliveries"
    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    payment_id: Mapped[str] = mapped_column(ForeignKey("payments.id"), index=True)
    event_id: Mapped[str]
    body: Mapped[str]
    status: Mapped[str]
    attempts: Mapped[int] = mapped_column(server_default="0")
    next_attempt_at: Mapped[datetime]
    last_status_code: Mapped[int | None]
    __table_args__ = (
        Index("ix_deliveries_due", "next_attempt_at", postgresql_where="status = 'pending'"),
    )


class SettingsRow(Base):
    __tablename__ = "settings"
    id: Mapped[int] = mapped_column(CheckConstraint("id = 1"), primary_key=True)
    webhook_mode: Mapped[str] = mapped_column(server_default="normal")
    delay_seconds: Mapped[int] = mapped_column(server_default="10")
    payment_outcome: Mapped[str] = mapped_column(server_default="succeeded")


class PaymentIn(BaseModel):
    merchant_reference: str = Field(min_length=1, max_length=100)
    amount_cents: StrictInt = Field(gt=0, le=100_000_000)
    currency: Literal["USD"]
    callback_url: HttpUrl


class PaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    merchant_reference: str
    amount_cents: int
    currency: str
    status: str
    created_at: datetime


class PaymentPage(BaseModel):
    items: list[PaymentOut]
    next_after: int | None


class OperatorSettings(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    webhook_mode: Literal["normal", "drop", "delay", "duplicate"] = "normal"
    delay_seconds: int = Field(default=10, ge=0, le=3600)
    payment_outcome: Literal["succeeded", "failed"] = "succeeded"


class ResendIn(BaseModel):
    new_event_id: bool = False


def now() -> datetime:
    return datetime.now(timezone.utc)


def new_delivery(payment: Payment, status: str = "pending", delay_seconds: int = 0) -> Delivery:
    event_id = f"evt_{uuid.uuid4()}"
    body = {
        "event_id": event_id,
        "created_at": now().isoformat(),
        "payment": PaymentOut.model_validate(payment).model_dump(mode="json"),
    }
    return Delivery(
        payment_id=payment.id,
        event_id=event_id,
        body=json.dumps(body, separators=(",", ":")),
        status=status,
        next_attempt_at=now() + timedelta(seconds=delay_seconds),
    )


def repeat_delivery(original: Delivery) -> Delivery:
    return Delivery(
        payment_id=original.payment_id,
        event_id=original.event_id,
        body=original.body,
        status="pending",
        next_attempt_at=now(),
    )


async def send(client: httpx.AsyncClient, delivery: Delivery, url: str) -> None:
    body = delivery.body.encode()
    signature = hmac.new(config.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    headers = {"Content-Type": "application/json", "X-Signature": signature}
    code = None
    try:
        code = (await client.post(url, content=body, headers=headers)).status_code
    except httpx.HTTPError as exc:
        log.warning("webhook %s attempt %s: %r", delivery.event_id, delivery.attempts, exc)
    values = {"last_status_code": code}
    if code is not None and 200 <= code < 300:
        values["status"] = "delivered"
    elif delivery.attempts > len(RETRY_DELAYS):
        values["status"] = "gave_up"
    else:
        delay = RETRY_DELAYS[delivery.attempts - 1]
        values["next_attempt_at"] = now() + timedelta(seconds=delay)
    log.info("webhook %s attempt %s: HTTP %s", delivery.event_id, delivery.attempts, code)
    async with Session.begin() as session:
        await session.execute(update(Delivery).where(Delivery.id == delivery.id).values(**values))


async def claim(limit: int) -> list[tuple[Delivery, str]]:
    """Забирает готовые доставки и сдвигает срок: если мок упадёт при отправке, они уйдут снова."""
    async with Session.begin() as session:
        rows = await session.execute(
            select(Delivery, Payment.callback_url)
            .join(Payment, Payment.id == Delivery.payment_id)
            .where(Delivery.status == "pending", Delivery.next_attempt_at <= now())
            .order_by(Delivery.next_attempt_at)
            .limit(limit)
        )
        due = [(delivery, url) for delivery, url in rows]
        for delivery, _ in due:
            delivery.attempts += 1
            delivery.next_attempt_at = now() + timedelta(seconds=CLAIM_SECONDS)
    return due


async def deliver_forever() -> None:
    active: set[asyncio.Task] = set()
    async with httpx.AsyncClient(timeout=DELIVERY_TIMEOUT) as client:
        while True:
            try:
                if free := MAX_PARALLEL_DELIVERIES - len(active):
                    for delivery, url in await claim(free):
                        task = asyncio.create_task(send(client, delivery, url))
                        active.add(task)
                        task.add_done_callback(active.discard)
            except Exception:
                log.exception("delivery loop failed, will retry")
                await asyncio.sleep(1)
            await asyncio.sleep(0.05)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(insert(SettingsRow).values(id=1).on_conflict_do_nothing())
    task = asyncio.create_task(deliver_forever())
    yield
    task.cancel()
    await engine.dispose()


app = FastAPI(title="Мок платёжного оператора", lifespan=lifespan)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.post("/payments", status_code=201)
async def create_payment(data: PaymentIn, response: Response) -> PaymentOut:
    async with Session.begin() as session:
        mode = await session.get_one(SettingsRow, 1)
        payment = await session.scalar(
            insert(Payment)
            .values(
                id=f"op_{uuid.uuid4()}",
                merchant_reference=data.merchant_reference,
                callback_url=str(data.callback_url),
                amount_cents=data.amount_cents,
                currency=data.currency,
                status=mode.payment_outcome,
            )
            .on_conflict_do_nothing(index_elements=["merchant_reference"])
            .returning(Payment)
        )
        if payment is None:
            payment = await session.scalar(
                select(Payment).where(Payment.merchant_reference == data.merchant_reference)
            )
            if payment.amount_cents != data.amount_cents:
                raise HTTPException(409, "merchant_reference уже использован с другой суммой")
            response.status_code = 200
            return payment
        delivery = new_delivery(
            payment,
            status="dropped" if mode.webhook_mode == "drop" else "pending",
            delay_seconds=mode.delay_seconds if mode.webhook_mode == "delay" else 0,
        )
        session.add(delivery)
        if mode.webhook_mode == "duplicate":
            session.add(repeat_delivery(delivery))
    return payment


@app.get("/payments")
async def list_payments(
    created_from: AwareDatetime | None = None,
    after: int = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
) -> PaymentPage:
    query = select(Payment).where(Payment.seq > after).order_by(Payment.seq).limit(limit + 1)
    if created_from:
        query = query.where(Payment.created_at >= created_from)
    async with Session() as session:
        payments = (await session.scalars(query)).all()
    page = payments[:limit]
    return PaymentPage(items=page, next_after=page[-1].seq if len(payments) > limit else None)


@app.get("/admin/settings")
async def get_settings() -> OperatorSettings:
    async with Session() as session:
        return await session.get_one(SettingsRow, 1)


@app.put("/admin/settings")
async def put_settings(data: OperatorSettings) -> OperatorSettings:
    async with Session.begin() as session:
        await session.execute(update(SettingsRow).values(**data.model_dump()))
    return data


@app.post("/admin/payments/{payment_id}/resend", status_code=202)
async def resend(payment_id: str, data: ResendIn) -> dict:
    async with Session.begin() as session:
        last = await session.scalar(
            select(Delivery)
            .where(Delivery.payment_id == payment_id)
            .order_by(Delivery.id.desc())
            .limit(1)
        )
        if last is None:
            raise HTTPException(404, "операция не найдена")
        if data.new_event_id:
            delivery = new_delivery(await session.get_one(Payment, payment_id))
        else:
            delivery = repeat_delivery(last)
        session.add(delivery)
    return {"event_id": delivery.event_id}
