import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app import history, orders, reconciliation, topups, webhooks
from app.db import Session, is_transient

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("shop")

app = FastAPI(title="Payments Recon: магазин")
app.include_router(topups.router)
app.include_router(orders.router)
app.include_router(webhooks.router)
app.include_router(reconciliation.router)
app.include_router(history.router)


@app.exception_handler(Exception)
async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
    if is_transient(exc):
        log.warning("%s %s: overloaded: %r", request.method, request.url.path, exc)
        return JSONResponse(
            {"detail": {"code": "overloaded", "message": "Сервис перегружен, повторите запрос"}},
            status_code=503,
            headers={"Retry-After": "1"},
        )
    return JSONResponse(
        {"detail": {"code": "internal_error", "message": "Внутренняя ошибка"}}, status_code=500
    )


@app.get("/api/health")
async def health() -> dict:
    async with Session() as session:
        await session.execute(text("SELECT 1"))
    return {"status": "ok"}
