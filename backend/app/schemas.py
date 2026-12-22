import uuid
from datetime import datetime
from typing import Annotated

from fastapi import Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt

MAX_AMOUNT_CENTS = 1_000_000

IdempotencyKey = Annotated[uuid.UUID, Header(alias="Idempotency-Key")]


def key_reused() -> HTTPException:
    return HTTPException(
        409, {"code": "idempotency_key_reused", "message": "Ключ использован с другой суммой"}
    )


class TopupIn(BaseModel):
    amount_cents: StrictInt = Field(ge=100, le=MAX_AMOUNT_CENTS)


class TopupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    amount_cents: int
    status: str
    status_reason: str | None
    operator_payment_id: str | None
    recovered_by_reconciliation: bool
    created_at: datetime
    credited_at: datetime | None


class OrderIn(BaseModel):
    amount_cents: StrictInt = Field(ge=1, le=MAX_AMOUNT_CENTS)


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    amount_cents: int
    status: str
    reject_reason: str | None
    created_at: datetime


class LedgerEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    kind: str
    source: str
    ref_id: str
    amount_cents: int
    created_at: datetime


class HistoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    balance_cents: int
    topups: list[TopupOut]
    orders: list[OrderOut]
    ledger: list[LedgerEntryOut]


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    trigger: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    fetched_count: int
    recovered_count: int
    unmatched_count: int
    errors_count: int
    error: str | None


class ReconciliationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    runs: list[RunOut]
    recovered_topups: list[TopupOut]
