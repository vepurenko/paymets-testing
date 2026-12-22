import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

DEMO_ACCOUNT_ID = 1


class Base(DeclarativeBase):
    # Ограничения CHECK, индексы и триггер журнала описаны в миграции alembic/versions/0001_initial.py.
    type_annotation_map = {int: BigInteger, str: Text, datetime: DateTime(timezone=True)}


class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    balance_cents: Mapped[int] = mapped_column(server_default="0")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Topup(Base):
    __tablename__ = "topups"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    idempotency_key: Mapped[uuid.UUID]
    amount_cents: Mapped[int]
    status: Mapped[str] = mapped_column(server_default="creating")
    status_reason: Mapped[str | None]
    operator_payment_id: Mapped[str | None]
    recovered_by_reconciliation: Mapped[bool] = mapped_column(server_default="false")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    credited_at: Mapped[datetime | None]


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    kind: Mapped[str]
    source: Mapped[str]
    ref_id: Mapped[str]
    amount_cents: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    idempotency_key: Mapped[uuid.UUID]
    amount_cents: Mapped[int]
    status: Mapped[str]
    reject_reason: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class WebhookEvent(Base):
    __tablename__ = "webhook_events"
    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    operator_event_id: Mapped[str | None]
    operator_payment_id: Mapped[str | None]
    payload: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    result: Mapped[str]
    deliveries_count: Mapped[int] = mapped_column(server_default="1")
    received_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_received_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ReconciliationRun(Base):
    __tablename__ = "reconciliation_runs"
    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    trigger: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="running")
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    finished_at: Mapped[datetime | None]
    fetched_count: Mapped[int] = mapped_column(server_default="0")
    recovered_count: Mapped[int] = mapped_column(server_default="0")
    unmatched_count: Mapped[int] = mapped_column(server_default="0")
    errors_count: Mapped[int] = mapped_column(server_default="0")
    error: Mapped[str | None]
