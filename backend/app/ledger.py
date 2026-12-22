"""Единственное место, где меняется баланс. Коммитит вызывающий код.

Порядок блокировок во всём сервисе:
webhook_events -> topups -> accounts -> orders -> ledger_entries.
"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Account, LedgerEntry, Order, Topup
from app.operator_client import OperatorPayment

CREDITED = "credited"
ALREADY_CREDITED = "already_credited"
UNKNOWN_OPERATION = "unknown_operation"
MISMATCH = "mismatch"
MARKED_FAILED = "marked_failed"
IGNORED_STATUS = "ignored_status"

# Под блокировкой нужны свежие значения, а не те, что сессия прочитала раньше.
FRESH = {"populate_existing": True}


async def lock_account(session: AsyncSession, account_id: int) -> Account:
    return (
        await session.scalars(
            select(Account)
            .where(Account.id == account_id)
            .with_for_update()
            .execution_options(**FRESH)
        )
    ).one()


async def apply_operation(session: AsyncSession, operation: OperatorPayment, source: str) -> str:
    """Связывает операцию оператора с пополнением и зачисляет её, если всё сошлось."""
    try:
        topup_id = uuid.UUID(operation.merchant_reference)
    except ValueError:
        return UNKNOWN_OPERATION
    topup = await session.scalar(
        select(Topup).where(Topup.id == topup_id).with_for_update().execution_options(**FRESH)
    )
    if topup is None:
        return UNKNOWN_OPERATION
    if topup.status == "credited":
        return ALREADY_CREDITED if topup.operator_payment_id == operation.id else MISMATCH
    if topup.status == "needs_review":
        return MISMATCH
    if topup.operator_payment_id not in (None, operation.id):
        topup.status, topup.status_reason = "needs_review", "operator_payment_id_mismatch"
        return MISMATCH

    topup.operator_payment_id = operation.id
    if operation.status == "failed":
        topup.status, topup.status_reason = "failed", "declined_by_operator"
        return MARKED_FAILED
    if operation.status != "succeeded":
        return IGNORED_STATUS
    if operation.amount_cents != topup.amount_cents or operation.currency != "USD":
        topup.status, topup.status_reason = "needs_review", "amount_or_currency_mismatch"
        return MISMATCH
    return await credit_topup(session, operation.id, source)


async def credit_topup(session: AsyncSession, operator_payment_id: str, source: str) -> str:
    """Идемпотентное зачисление: повторный вызов для той же операции ничего не меняет."""
    topup = await session.scalar(
        select(Topup)
        .where(Topup.operator_payment_id == operator_payment_id)
        .with_for_update()
        .execution_options(**FRESH)
    )
    if topup is None:
        return UNKNOWN_OPERATION
    if topup.status == "credited":
        return ALREADY_CREDITED
    if topup.status == "needs_review":
        return MISMATCH

    account = await lock_account(session, topup.account_id)
    entry_id = await session.scalar(
        insert(LedgerEntry)
        .values(
            account_id=account.id,
            kind="topup",
            source=source,
            ref_id=operator_payment_id,
            amount_cents=topup.amount_cents,
        )
        .on_conflict_do_nothing(constraint="uq_ledger_kind_ref")
        .returning(LedgerEntry.id)
    )
    if entry_id is None:
        return ALREADY_CREDITED
    account.balance_cents += topup.amount_cents
    topup.status, topup.status_reason = "credited", None
    topup.credited_at = func.now()
    topup.recovered_by_reconciliation = source == "reconciliation"
    return CREDITED


async def pay_order(
    session: AsyncSession, account_id: int, idempotency_key: uuid.UUID, amount_cents: int
) -> tuple[Order, bool]:
    """Создаёт заказ сразу с итоговым статусом. Второе значение — создан ли он этим вызовом."""
    # Счёт блокируем до вставки заказа: внешний ключ берёт на счёт KEY SHARE,
    # и два заказа, вставленные раньше блокировки, ждали бы друг друга.
    account = await lock_account(session, account_id)
    existing = await session.scalar(
        select(Order).where(
            Order.account_id == account_id, Order.idempotency_key == idempotency_key
        )
    )
    if existing is not None:
        return existing, False

    paid = account.balance_cents >= amount_cents
    order = Order(
        id=uuid.uuid4(),
        account_id=account_id,
        idempotency_key=idempotency_key,
        amount_cents=amount_cents,
        status="paid" if paid else "rejected",
        reject_reason=None if paid else "insufficient_funds",
    )
    session.add(order)
    if paid:
        session.add(
            LedgerEntry(
                account_id=account_id,
                kind="order_payment",
                source="order_payment",
                ref_id=str(order.id),
                amount_cents=-amount_cents,
            )
        )
        account.balance_cents -= amount_cents
    await session.flush()
    return order, True
