import asyncio
import hashlib
import hmac
import json
import os
import re
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest

from main import config

TEST_DB = re.sub(r"/[^/]+$", "/operator_test", config.operator_database_url)


class Mock:
    def __init__(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"

    def start(self):
        self.process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "main:app", "--port", str(self.port)]
            + ["--log-level", "warning"],
            cwd=Path(__file__).parent.parent,
            env=os.environ | {"OPERATOR_DATABASE_URL": TEST_DB},
        )
        for _ in range(200):
            try:
                httpx.get(f"{self.url}/health", timeout=1)
                return
            except httpx.TransportError:
                time.sleep(0.1)
        raise RuntimeError("мок не поднялся")

    def kill(self):
        self.process.kill()
        self.process.wait()


class Receiver:
    """Приёмник вебхуков: запоминает запросы и отвечает заданными кодами, затем 200."""

    def __init__(self):
        self.requests, self.codes = [], []

    async def handle(self, reader, writer):
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        headers = dict(re.findall(r"(?m)^([\w-]+): (.*?)\r$", head.lower()))
        body = await reader.readexactly(int(headers["content-length"]))
        self.requests.append((headers["x-signature"], body))
        code = self.codes.pop(0) if self.codes else 200
        writer.write(f"HTTP/1.1 {code} X\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
        await writer.drain()
        writer.close()

    async def wait(self, count, timeout=10):
        deadline = time.monotonic() + timeout
        while len(self.requests) < count:
            assert time.monotonic() < deadline, f"пришло {len(self.requests)} из {count}"
            await asyncio.sleep(0.02)
        return [json.loads(body) for _, body in self.requests]


@pytest.fixture(scope="session")
def mock():
    server = Mock()
    server.start()
    yield server
    server.kill()


@pytest.fixture
async def api(mock):
    async with httpx.AsyncClient(base_url=mock.url, timeout=10) as client:
        await client.put("/admin/settings", json={})
        yield client


@pytest.fixture
async def receiver():
    target = Receiver()
    server = await asyncio.start_server(target.handle, "127.0.0.1", 0)
    target.url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/hook"
    yield target
    server.close()


async def create(api, receiver, amount=1000, reference=None):
    return await api.post(
        "/payments",
        json={
            "merchant_reference": reference or str(uuid.uuid4()),
            "amount_cents": amount,
            "currency": "USD",
            "callback_url": receiver.url,
        },
    )


async def test_webhook_is_signed_and_matches_payment(api, receiver):
    payment = (await create(api, receiver)).json()
    [event] = await receiver.wait(1)
    signature, body = receiver.requests[0]
    expected = hmac.new(config.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    assert signature == expected
    assert event["payment"] == payment
    assert payment["status"] == "succeeded"


async def test_same_reference_returns_same_payment(api, receiver):
    reference = str(uuid.uuid4())
    responses = await asyncio.gather(*(create(api, receiver, 500, reference) for _ in range(5)))
    assert sorted(r.status_code for r in responses) == [200, 200, 200, 200, 201]
    assert len({r.json()["id"] for r in responses}) == 1
    assert (await create(api, receiver, 501, reference)).status_code == 409


async def test_pagination_returns_every_payment_once(api, receiver):
    await api.put("/admin/settings", json={"webhook_mode": "drop"})
    first = (await create(api, receiver)).json()
    created = [first["id"]] + [(await create(api, receiver)).json()["id"] for _ in range(4)]
    seen, after = [], 0
    while after is not None:
        params = {"created_from": first["created_at"], "after": after, "limit": 2}
        page = (await api.get("/payments", params=params)).json()
        seen += [item["id"] for item in page["items"]]
        after = page["next_after"]
    assert seen == created


async def test_drop_then_resend(api, receiver):
    await api.put("/admin/settings", json={"webhook_mode": "drop"})
    payment = (await create(api, receiver)).json()
    await asyncio.sleep(0.5)
    assert receiver.requests == []
    for new_event_id in (False, True):
        await api.post(
            f"/admin/payments/{payment['id']}/resend", json={"new_event_id": new_event_id}
        )
    events = await receiver.wait(2)
    assert len({event["event_id"] for event in events}) == 2
    assert (await api.post("/admin/payments/op_x/resend", json={})).status_code == 404


async def test_delay(api, receiver):
    await api.put("/admin/settings", json={"webhook_mode": "delay", "delay_seconds": 1})
    started = time.monotonic()
    await create(api, receiver)
    await receiver.wait(1)
    assert time.monotonic() - started >= 1


async def test_duplicate_sends_same_event_twice(api, receiver):
    await api.put("/admin/settings", json={"webhook_mode": "duplicate"})
    await create(api, receiver)
    events = await receiver.wait(2)
    assert events[0] == events[1]


async def test_failed_outcome(api, receiver):
    await api.put("/admin/settings", json={"payment_outcome": "failed"})
    await create(api, receiver)
    [event] = await receiver.wait(1)
    assert event["payment"]["status"] == "failed"


async def test_retries_after_503(api, receiver):
    receiver.codes = [503]
    await create(api, receiver)
    events = await receiver.wait(2)
    assert events[0] == events[1]


async def test_pending_webhook_survives_mock_restart(mock, api, receiver):
    await api.put("/admin/settings", json={"webhook_mode": "delay", "delay_seconds": 2})
    payment = (await create(api, receiver)).json()
    mock.kill()
    mock.start()
    [event] = await receiver.wait(1)
    assert event["payment"]["id"] == payment["id"]
