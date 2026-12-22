"""Сверка: находит у оператора успешные операции, о которых не пришёл вебхук, и зачисляет их."""

import logging
from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from app import operator_client
from app.db import Session, engine
from app.ledger import CREDITED, MISMATCH, UNKNOWN_OPERATION, apply_operation
from app.models import ReconciliationRun, Topup
from app.operator_client import OperatorPayment
from app.schemas import ReconciliationOut, RunOut

log = logging.getLogger("shop.reconciliation")
router = APIRouter(prefix="/api/reconciliation")

LOCK_KEY = 20261222

# Окно начинается не позже последней сверки без ошибок и самого старого незавершённого
# пополнения, поэтому простой любой длины не оставляет пропусков. Одних незавершённых мало:
# деньги могут прийти и по failed-пополнению. 5 минут — запас на расхождение часов.
WINDOW_START = text("""
    SELECT least(
        now() - interval '24 hours',
        (SELECT min(created_at) FROM topups WHERE status IN ('creating', 'pending')),
        coalesce(
            (SELECT max(started_at) FROM reconciliation_runs
             WHERE status = 'completed' AND errors_count = 0),
            (SELECT min(created_at) FROM topups)
        )
    ) - interval '5 minutes'
""")


async def run_reconciliation(trigger: str) -> ReconciliationRun | None:
    """Выполняет одну сверку. None означает, что другая сверка уже идёт."""
    async with engine.connect() as connection:
        # Отдельное соединение держит блокировку весь запуск и ведёт его запись.
        # AUTOCOMMIT: без открытой транзакции на всё время обхода.
        connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
        if not await connection.scalar(select(func.pg_try_advisory_lock(LOCK_KEY))):
            return None
        try:
            run_id = await _run_locked(connection, trigger)
        finally:
            # Возврат в пул не снимает сессионную блокировку, поэтому явно.
            try:
                await connection.execute(select(func.pg_advisory_unlock(LOCK_KEY)))
            except Exception:
                # Сервер снимет блокировку сам, когда соединение закроется.
                log.exception("advisory unlock failed, closing the connection")
                await connection.invalidate()
    async with Session() as session:
        return await session.get_one(ReconciliationRun, run_id)


async def _run_locked(connection: AsyncConnection, trigger: str) -> int:
    async def save(run_id: int, **values) -> None:
        await connection.execute(
            update(ReconciliationRun).where(ReconciliationRun.id == run_id).values(**values)
        )

    # Блокировка у нас, значит прежние running принадлежат упавшим процессам.
    await connection.execute(
        update(ReconciliationRun)
        .where(ReconciliationRun.status == "running")
        .values(status="interrupted", finished_at=func.now())
    )
    run_id, started_at = (
        await connection.execute(
            insert(ReconciliationRun)
            .values(trigger=trigger)
            .returning(ReconciliationRun.id, ReconciliationRun.started_at)
        )
    ).one()
    counts = {"fetched_count": 0, "recovered_count": 0, "unmatched_count": 0, "errors_count": 0}
    try:
        created_from = await connection.scalar(WINDOW_START)
        after = 0
        while after is not None:
            page = await operator_client.list_payments(created_from, after)
            await _process_page(page.items, counts)
            await save(run_id, **counts)
            after = page.next_after
        if not counts["errors_count"]:
            await _close_never_created(started_at)
    except Exception as exc:
        log.exception("reconciliation %s failed", run_id)
        await save(run_id, status="failed", finished_at=func.now(), error=repr(exc), **counts)
    else:
        await save(run_id, status="completed", finished_at=func.now())
    log.info("reconciliation %s: %s", run_id, counts)
    return run_id


async def _process_page(operations: list[OperatorPayment], counts: dict[str, int]) -> None:
    counts["fetched_count"] += len(operations)
    async with Session() as session:
        rows = await session.execute(
            select(Topup.operator_payment_id, Topup.status).where(
                Topup.operator_payment_id.in_([operation.id for operation in operations]),
                Topup.status.in_(["credited", "failed"]),
            )
        )
        settled = {payment_id: status for payment_id, status in rows}
    unmatched = []
    for operation in operations:
        status = settled.get(operation.id)
        if status == "credited" or (status == "failed" and operation.status == "failed"):
            continue
        try:
            # Своя короткая транзакция: зачисленное не теряется при падении на следующей операции.
            async with Session.begin() as session:
                result = await apply_operation(session, operation, "reconciliation")
        except Exception:
            log.exception("reconciliation: operation %s failed", operation.id)
            counts["errors_count"] += 1
            continue
        if result == CREDITED:
            counts["recovered_count"] += 1
            log.info("reconciliation: recovered %s", operation.id)
        elif result in (UNKNOWN_OPERATION, MISMATCH):
            unmatched.append(f"{operation.id} ({result})")
    if unmatched:
        counts["unmatched_count"] += len(unmatched)
        log.warning("reconciliation: not matched: %s", ", ".join(unmatched))


async def _close_never_created(started_at: datetime) -> None:
    """Оператор так и не узнал об этих пополнениях: вызов оборвался до создания операции."""
    async with Session.begin() as session:
        await session.execute(
            update(Topup)
            .where(
                Topup.status == "creating",
                Topup.operator_payment_id.is_(None),
                Topup.created_at < started_at - timedelta(minutes=5),
            )
            .values(status="failed", status_reason="not_found_at_operator")
        )


@router.post("/runs")
async def start_run() -> RunOut:
    run = await run_reconciliation("manual")
    if run is None:
        raise HTTPException(
            409, {"code": "reconciliation_in_progress", "message": "Сверка уже идёт"}
        )
    return run


@router.get("")
async def get_reconciliation() -> ReconciliationOut:
    async with Session() as session:
        runs = await session.scalars(
            select(ReconciliationRun).order_by(ReconciliationRun.id.desc()).limit(20)
        )
        recovered = await session.scalars(
            select(Topup)
            .where(Topup.recovered_by_reconciliation)
            .order_by(Topup.credited_at.desc())
            .limit(50)
        )
        return ReconciliationOut(runs=runs.all(), recovered_topups=recovered.all())
