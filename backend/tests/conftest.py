import asyncio
import itertools
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from app.config import settings

BACKEND_DIR = Path(__file__).parent.parent
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", re.sub(r"/[^/]+$", "/payments_test", settings.database_url)
)
assert TEST_DATABASE_URL != settings.database_url, "тесты очищают таблицы, рабочая база запрещена"

# До импорта app.db: тестовый процесс и запущенное приложение работают с одной тестовой базой.
os.environ["DATABASE_URL"] = settings.database_url = TEST_DATABASE_URL

from sqlalchemy import func, select, text  # noqa: E402

from app.db import Session, engine  # noqa: E402
from app.models import Account, LedgerEntry  # noqa: E402

# Мок в соседнем контейнере должен достучаться до приложения из этого процесса.
LOCAL = "127.0.0.1" in settings.operator_url or "localhost" in settings.operator_url
APP_HOST = "127.0.0.1" if LOCAL else socket.gethostbyname(socket.gethostname())


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind((APP_HOST, 0))
        return sock.getsockname()[1]


class RoundRobin(httpx.AsyncHTTPTransport):
    """Чередует запросы между процессами приложения, как балансировщик."""

    def __init__(self, ports: list[int]):
        super().__init__(limits=httpx.Limits(max_connections=100))
        self.ports = itertools.cycle(ports)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        request.url = request.url.copy_with(port=next(self.ports))
        return await super().handle_async_request(request)


class AppServer:
    """Два процесса uvicorn: блокировки и гонки между процессами реальны.

    Не --workers 2: на Windows воркеры делят сокет, и часть соединений зависает.
    """

    def __init__(self, operator_url: str | None = None):
        self.ports = [free_port(), free_port()]
        self.url = f"http://{APP_HOST}:{self.ports[0]}"
        self.webhook_url = f"{self.url}/api/webhooks/operator"
        self.env = os.environ | {
            "WEBHOOK_CALLBACK_URL": self.webhook_url,
            "OPERATOR_URL": operator_url or settings.operator_url,
        }
        self.processes: list[subprocess.Popen] = []

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.url, timeout=30, transport=RoundRobin(self.ports)
        )

    def start(self) -> None:
        self.processes = [
            subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", APP_HOST]
                + ["--port", str(port), "--log-level", "warning"],
                cwd=BACKEND_DIR,
                env=self.env,
                start_new_session=True,
            )
            for port in self.ports
        ]
        deadline = time.monotonic() + 30
        for port in self.ports:
            while True:
                try:
                    httpx.get(f"http://{APP_HOST}:{port}/api/health", timeout=2).raise_for_status()
                    break
                except httpx.HTTPError:
                    if time.monotonic() > deadline:
                        self.kill()
                        raise RuntimeError("приложение не поднялось за 30 секунд") from None
                    time.sleep(0.1)

    def kill(self) -> None:
        """Аварийная остановка без graceful shutdown. Повторный вызов безопасен."""
        for process in self.processes:
            if sys.platform == "win32":
                # python.exe в venv — обёртка, поэтому снимаем дерево процессов.
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True
                )
            else:
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        self.processes = []


@pytest.fixture(scope="session", autouse=True)
def schema():
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND_DIR, check=True)


@pytest.fixture(scope="session")
def server(schema):
    app_server = AppServer()
    app_server.start()
    yield app_server
    app_server.kill()


@pytest.fixture(scope="session")
async def client(server):
    async with server.client() as http:
        yield http


@pytest.fixture(scope="session", autouse=True)
async def dispose_engine():
    yield
    await engine.dispose()


async def reset_database() -> None:
    async with Session.begin() as session:
        await session.execute(
            text("TRUNCATE topups, ledger_entries, orders, webhook_events, reconciliation_runs")
        )
        await session.execute(text("UPDATE accounts SET balance_cents = 0"))


@pytest.fixture(autouse=True)
async def clean_database(schema):
    await reset_database()


async def assert_money(balance_cents: int, entries: int) -> None:
    """Остаток, сумма журнала и число записей; кэш баланса всегда равен журналу."""
    async with Session() as session:
        balance = await session.scalar(select(Account.balance_cents))
        total, count = (
            await session.execute(
                select(func.coalesce(func.sum(LedgerEntry.amount_cents), 0), func.count())
            )
        ).one()
    assert balance == total, "кэш баланса разошёлся с журналом"
    assert (balance, count) == (balance_cents, entries)


async def wait_for(check, timeout: float = 15):
    """Ждёт, пока check() не вернёт истинное значение."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := await check():
            return result
        await asyncio.sleep(0.05)
    raise AssertionError("условие не выполнено за отведённое время")


@pytest.fixture
async def operator():
    """Настоящий мок оператора; после теста возвращается в обычный режим."""
    async with httpx.AsyncClient(base_url=settings.operator_url, timeout=10) as http:
        await http.put("/admin/settings", json={})
        yield http
        await http.put("/admin/settings", json={})
