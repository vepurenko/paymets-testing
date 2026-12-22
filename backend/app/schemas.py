import uuid
from datetime import datetime
from typing import Annotated

from fastapi import Header
from pydantic import BaseModel, ConfigDict, Field, StrictInt

MAX_AMOUNT_CENTS = 1_000_000

IdempotencyKey = Annotated[uuid.UUID, Header(alias="Idempotency-Key")]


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
