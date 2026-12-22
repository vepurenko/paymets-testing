"""Всплеск: сотни одновременных пополнений, каждый вебхук приходит дважды.

В Docker:  docker compose exec -T -e API=http://localhost:8000 -e MOCK=http://mock-operator:8001 \
               backend python - < scripts/burst.py
Локально:  .venv/Scripts/python.exe scripts/burst.py
API может быть списком адресов через запятую. Во время проверки не меняйте баланс вручную.
"""

import asyncio
import os
import time
import uuid

import httpx

APIS = os.environ.get("API", "http://127.0.0.1:8000").split(",")
MOCK = os.environ.get("MOCK", "http://127.0.0.1:8001")
COUNT = int(os.environ.get("COUNT", "300"))
AMOUNT = 100


async def main() -> None:
    limits = httpx.Limits(max_connections=COUNT)
    async with httpx.AsyncClient(timeout=30, limits=limits) as http:
        retries = 0

        async def balance() -> int:
            return (await http.get(f"{APIS[0]}/api/history")).json()["balance_cents"]

        async def topup(number: int) -> tuple[str, float]:
            nonlocal retries
            headers = {"Idempotency-Key": str(uuid.uuid4())}
            started = time.monotonic()
            for attempt in range(60):
                try:
                    response = await http.post(
                        f"{APIS[(number + attempt) % len(APIS)]}/api/topups",
                        json={"amount_cents": AMOUNT},
                        headers=headers,
                    )
                    if response.status_code < 500:
                        response.raise_for_status()
                        return response.json()["id"], time.monotonic() - started
                except httpx.TransportError:
                    pass
                retries += 1
                await asyncio.sleep(1)
            raise SystemExit("ОШИБКА: API не ответил за 60 попыток")

        async def credited(topup_id: str) -> bool:
            try:
                topup = (await http.get(f"{APIS[0]}/api/topups/{topup_id}")).json()
            except httpx.TransportError:
                return False
            return topup.get("status") == "credited"

        before = await balance()
        await http.put(f"{MOCK}/admin/settings", json={"webhook_mode": "duplicate"})
        started = time.monotonic()
        try:
            results = await asyncio.gather(*(topup(number) for number in range(COUNT)))
        finally:
            await http.put(f"{MOCK}/admin/settings", json={"webhook_mode": "normal"})
        accepted = time.monotonic() - started

        waiting = [topup_id for topup_id, _ in results]
        while waiting and time.monotonic() - started < 90:
            waiting = [i for i in waiting if not await credited(i)]
        finished = time.monotonic() - started
        await asyncio.sleep(1)  # дубли вебхуков, которые ещё в пути

        latency = sorted(seconds for _, seconds in results)
        change = await balance() - before
        print(f"пополнений: {COUNT}, повторов из-за 503 и обрывов: {retries}")
        print(f"приняты за {accepted:.1f} с, все зачислены за {finished:.1f} с")
        print(f"время ответа: медиана {latency[COUNT // 2]:.2f} с, p95 {latency[COUNT * 95 // 100]:.2f} с")
        print(f"баланс вырос на {change}, ожидали {COUNT * AMOUNT}")
        if waiting or change != COUNT * AMOUNT:
            raise SystemExit(f"ОШИБКА: не зачислено {len(waiting)}, разница {change - COUNT * AMOUNT}")
        print("ПРОВЕРКА ПРОЙДЕНА")


asyncio.run(main())
