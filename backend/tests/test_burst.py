import asyncio

import httpx

from tests.conftest import AppServer, assert_money, wait_for
from tests.helpers import key, webhook_events

COUNT = 300


async def test_burst_with_duplicates_and_api_restart_credits_each_topup_once(client, operator):
    app_server = AppServer()
    await asyncio.to_thread(app_server.start)
    try:
        async with app_server.client() as http:
            accepted = []

            async def topup():
                headers = key()
                while True:
                    try:
                        response = await http.post(
                            "/api/topups", json={"amount_cents": 100}, headers=headers
                        )
                        if response.status_code < 500:
                            assert response.status_code in (200, 201), response.text
                            accepted.append(response.json()["id"])
                            return
                    except httpx.TransportError:
                        pass
                    await asyncio.sleep(0.5)

            await operator.put("/admin/settings", json={"webhook_mode": "duplicate"})
            burst = asyncio.gather(*(topup() for _ in range(COUNT)))

            async def in_progress():
                return len(accepted) > COUNT // 10

            await wait_for(in_progress, timeout=30)
            await asyncio.to_thread(app_server.kill)
            assert len(accepted) < COUNT, "перезапуск должен попасть в середину всплеска"
            await asyncio.to_thread(app_server.start)
            await burst
            assert len(set(accepted)) == COUNT

            async def all_credited():
                await http.post("/api/reconciliation/runs")
                events = [event for event in await webhook_events() if event.result == "error"]
                history = (await http.get("/api/history")).json()
                return not events and history["balance_cents"] >= COUNT * 100

            await wait_for(all_credited, timeout=60)
            await asyncio.sleep(3)  # повторные доставки после перезапуска
        await assert_money(COUNT * 100, COUNT)
    finally:
        app_server.kill()
